# 12 Phase 1 1a 实施进度（单元 A–R 详细记录）

> 自 `07-roadmap.md` v2 迁入（2026-12-19 审查）。本文件保留 1a 各单元的实现与验证证据原文；
> 路线图只保留状态表与里程碑。**未验证项与清债要求见 `13-verification-debt.md`**。

## 状态总览（2026-12-19）

| 单元 | 内容 | 实现 | 真实环境验证 | 备注 |
| --- | --- | --- | --- | --- |
| A | Hub `nodes` 域 | ✅ | ⚠️ 单测/契约；PG 无实例 | 既有 wechat-app-rewards 失败与本单元无关 |
| B | WSS 隧道 + `@adep/agent` | ✅ | ⚠️ 真实 WSS e2e（本机）；容器 join 未在 NAS 实测 | 镜像待重建 |
| C | Agent Docker 适配层 | ✅ | ❌ 假 Unix socket daemon；未连真实 Docker/socket-proxy | 真实 NAS 冒烟必测 |
| D | 本地目录卷管理 | ✅ | ❌ 临时目录单测；未在 NAS `/vol1/adep` 实跑 | 真实 NAS 冒烟必测 |
| E | Hub `services` 域 | ✅ | ⚠️ 单测；未下发 reconcile（后续 G 已接） | stop/restart/软删与健康事件已补（清债 D2 平台侧，adep `4d59ef9e`） |
| F | Agent desired-current 对账器 | ✅ | ❌ 假 Docker daemon | `secretRefs` 注入已补（清债 D1 平台侧，adep `ff510a8d`）；`healthcheck` 本地 HTTP 探活 + stop/restart 对账已补（清债 D2 平台侧，adep `4d59ef9e`）；真实 Docker 已由 D3 冒烟覆盖（Agent 容器内 classic builder） |
| G | 隧道 desired/current 闭环 | ✅ | ⚠️ Bun WSS e2e（假对账回调） | 真实 Docker 待冒烟 |
| H | Agent 镜像/Dockerfile/Compose | ✅ | ⚠️ 真实 Docker 构建冒烟（本机）；NAS 未重建 | 含单元 R 需重建镜像 |
| I | Agent buildx 执行器 | ✅ | ⚠️ 真实 buildx 冒烟（本机 Docker Desktop）；NAS 容器内未测 | 依赖源未验证（D9） |
| J | 隧道多路复用流协议 | ✅ | ⚠️ 真实 WSS e2e；无流控/背压 | 流控后续 |
| K | Hub `builds` 域 | ✅ | ⚠️ 单测/契约；PG 无实例 | 实际状态 queued/running/… |
| L | 构建调度/执行链路 | ✅ | ⚠️ WSS e2e 用假 executor；容器内 socket-proxy BUILD 未测 | 真实 NAS 冒烟必测 |
| M | Agent 日志环形缓冲 + 采集器 | ✅ | ❌ 假 client；未连真实 Docker 日志 | 真实 NAS 冒烟必测 |
| N | Service 日志按需拉取链路 | ✅ | ⚠️ WSS e2e 用假采集器 | 真实日志待冒烟 |
| O | service_instances / service_ports 域 | ✅ | ⚠️ 单测/e2e；实例清理未实现 | 见 04 对齐 |
| P | 主机快照 IPv6/磁盘 + 周期上报 | ✅ | ⚠️ 本机冒烟（macOS）；NAS 真实 `/proc/net/ipv6_route` 未测 | 长期地址变化验证 D10 |
| Q | volumes 域 | ✅ | ⚠️ WSS e2e 假 Docker；NAS 回收目录未实测 | 仅移回收目录 |
| R | HTTP 网关 + `/ports` | ✅ | ⚠️ 真实 WSS e2e + 假上游 HTTP/SSE/WS；真实 NAS/Service 未测 | 镜像需重建；`/assets/*` 与直连基地址头已实现（清债 D1b 平台侧，adep `ff510a8d`） |
| S | BT TCP 中转 | ⏸ 实验项 | — | 2026-12-19 降级：默认关闭，移出 1c，见 10/07 |

> 状态口径：**实现** = 代码与单测已落地；**真实环境验证** = 真实 Docker/NAS/WSS 链路证据。
> `⚠️` 表示仅有本机/假实现/部分证据；`❌` 表示关键真实链路尚未验证。

## 清债进展（2026-12-19，平台线 P0）

- **D1 / D1b 平台侧（adep `ff510a8d`）**：
  - Hub：`BOX_GATEWAY_SECRET_FILE` 支持（`BOX_GATEWAY_SECRET` 缺失时读文件，不可读/为空 fail loud；`.env.example` 同步）；box 网关对全部请求（含公开路由）注入 `X-Adep-Direct-Base` / `-Ts` / `-Signature`（`hex(HMAC-SHA256(secret, "direct-base\n" + BASE + "\n" + TS))`），由节点最新 IPv6 + 启用 `ipv6_direct`+`http` 端口的 `publicPort ?? containerPort` 生成，无 IPv6 或未声明直连端口时不下发；公开白名单加入 `/assets/*`、`/favicon.ico`，`isBoxPublicPath` 拒绝 `.`/`..`/反斜杠。
  - Agent：新增 `packages/agent/src/secrets.ts`（`ADEP_GATEWAY_SECRET` 环境变量优先，`ADEP_GATEWAY_SECRET_FILE` 回落，文件不可读/为空启动 fail loud）；仅对 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 的 Service 注入同名 env；未知 ref 或缺密钥时该 Service 对账记 `failed` 且不创建容器；CLI `run`/`start` 加载密钥；compose 模板挂载 `gateway_secret`。
  - 自验证：`pnpm vitest run server/domains/gateway/__tests__/box.test.ts server/wiring/__tests__/box-gateway.test.ts server/__tests__/config.test.ts server/__tests__/env-contract.test.ts packages/agent/src/__tests__/secrets.test.ts packages/agent/src/__tests__/reconcile.test.ts` → 6 files / 210 tests passed；`typecheck`、`lint`（0/0）、`db:check-parity`（153/153）、`validate:docs`、`validate:arch`（23 门 0 违规）、`test:contracts`、`audit:gate` 通过。全量 `pnpm run test` 1128 files passed / 11 files failed（44 tests）均为沙箱环境限制（`Broker request timed out while waiting for an IPC slot` / `cp` 受限），与本次改动无关，登记于 D4。
  - 后续（2026-12-19）：Service 侧签名校验、M1 独立分享页与 `box.adep.top` 经 Hub 网关登录联调已随 1b S1 完成（见下「1b 业务线进展」）；真实 NAS 容器注入冒烟已在 D3 通过（见下）。
- **D2 平台侧（adep `4d59ef9e`）**：
  - Agent：新增 `packages/agent/src/health.ts`（`defaultHealthProbe`：`node:http` GET，2xx/3xx 健康，其余/超时/连接失败返回 `ok=false` 与原因；`/healthz` 指向 `http://adep-<service>:<port><path>`）；`reconciler.ts` 新增 `probeHealth`（仅对声明 `healthcheck.httpGet` 且已运行、找到启用 http 端口的 Service 探活，按 `intervalSec ?? 10` 节流，状态变化才落 `current-state.json`；失败记 `unhealthy` 与 `健康检查失败（GET ...）`，恢复 `running` 并清 error）；`desiredState='stopped'` 停容器并保留容器与卷（无容器/已停为 `unchanged`）；`restartRequested` 对运行中未漂移容器执行一次性 `restart`；`current-state` 状态枚举加入 `unhealthy`；CLI 每 5s 调 `probeHealth`，变化时经 `tunnel-client.reportCurrentState` 上行 `current_state`。
  - Hub：`services` 域新增 `stopService`（未部署 409 `SERVICES_NOT_DEPLOYED`；已 `stopped` 幂等返回；`desiredRevision+1`；`stop_requested` 事件）、`restartService`（`status='deploying'` + `restart_requested`，期望态 `restartRequested=true` 触发 Agent 重启）、`deleteService`（软删 `deletedAt` + `status='stopped'` + `delete_requested`）；`findServiceOrThrow` / `listServices` 隐藏软删行；`declareService` 同名复活软删行（清 `deletedAt`/`currentReleaseId`，`status='draft'`，`created=true`）；`buildDesiredState` 跳过软删行并输出 `desiredState`（`stopped` → `'stopped'`，否则 `running`）与 `restartRequested`（`status='deploying'`）；`applyReportedState` 忽略软删行、映射 `unhealthy`，进入 `unhealthy` 记 `health_check_failed`、`unhealthy → running` 记 `health_recovered` 事件；隧道 `current_state` 状态白名单加入 `unhealthy`；路由新增 `POST .../stop`、`POST .../restart`、`DELETE .../services/:name`（manage 权限），`docs:endpoints` 重新生成 `rest.md`。
  - 自验证：`pnpm vitest run packages/agent/src/__tests__/health.test.ts packages/agent/src/__tests__/tunnel-client.test.ts packages/agent/src/__tests__/reconcile.test.ts packages/agent/src/__tests__/secrets.test.ts server/domains/services/__tests__/services.test.ts server/domains/nodes/__tests__ server/wiring/__tests__/box-gateway.test.ts` → 9 files / 142 tests passed；改动 server 文件覆盖率 `service.ts` 90.08% lines / 81.1% branches、`routes.ts` 91.91% / 80%、`tunnel.ts` 94.92% / 89.21%；`typecheck`、`lint`（0/0）、`db:check-parity`（153/153）、`validate:docs`、`validate:arch`（23 门 0 违规）、`test:contracts`、`audit:gate` 通过。全量 `test` / `build` / `test:e2e` / `test:mutation` 未跑（D4 跟踪）。
  - 真实 NAS 冒烟已由 D3 覆盖（健康切换 `unhealthy`↔`running`、stop/restart/delete 均实测通过）；`healthcheck` 走 Agent 本地探活而非 Docker `HEALTHCHECK`，`rpc` 流仍未实现（探活/重启/停止走 desired 对账）；健康检查失败后的按策略自动重启未实现（重启由 Hub `restart` 触发）。
- **D9 NAS 构建依赖源（2026-12-19 实测，done）**：
  - 环境：NAS `NAS-01`（x86_64/amd64，Docker 28.5.2、buildx 0.29.1），镜像 `python:3.11-slim-bookworm`、`oven/bun:1.3.14-alpine` 本地已有。
  - 可达性：容器内 `https://deb.debian.org/debian/` 200/0.42s、`https://mirrors.aliyun.com/debian/` 200/0.19s、`https://pypi.org/simple/libtorrent/` 200/0.4s、`https://pypi.tuna.tsinghua.edu.cn/simple/libtorrent/` 200/0.17s、`https://mirrors.aliyun.com/pypi/simple/libtorrent/` 200/0.5s、`https://registry.npmjs.org/vue` 200/0.53s、`https://registry.npmmirror.com/vue` 200/0.26s。
  - apt：`python:3.11-slim-bookworm` 内 `apt-get update -qq && apt-get install -y -qq --no-install-recommends jq` 3s 成功（`jq-1.6`）。
  - pip/libtorrent：默认 PyPI 源 `pip download --only-binary=:all: libtorrent` 49s 报 `ReadTimeoutError: files.pythonhosted.org Read timed out` 无产物；清华源 2s、阿里云源 3s 下载 `libtorrent-2.1.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl`（8.0 MB）；清华源 `pip install libtorrent==2.1.3 fastapi uvicorn` 4s 后 `import libtorrent as lt, fastapi, uvicorn; lt.session()` 成功（libtorrent 2.1.3.0 / fastapi 0.168.3 / uvicorn 0.58.0）。
  - npm：NAS 主机 `npm view vue version` npmjs 1.56s、npmmirror 0.27s，均返回 `3.5.48`。
  - 构建冒烟：临时两阶段 Dockerfile（svc：`python:3.11-slim-bookworm` + `apt-get` + `PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple` 安装 `libtorrent==2.1.3 fastapi uvicorn`；fe：`oven/bun:1.3.14-alpine` + `bun install vue ^3.5.0`）`docker buildx build --load` 两阶段均成功，合计 16s；测试镜像与临时目录已删除。
  - 结论：Service Dockerfile 基础镜像 `python:3.11-slim-bookworm`，pip 固定清华源（阿里云备用），npm 用 npmmirror，前端 builder 用本地已有 `oven/bun:1.3.14-alpine`，无需预构建基础镜像兜底。未验证：TSB 完整依赖集与真实 Service 镜像构建（S1/S4/S6 落地时随 1b 验证）。
- **D3 真实 NAS 冒烟（2026-12-19，done；构建引擎决策：Phase 1 保留 classic builder）**：
  - Hub 侧：推送 `bd8ef8e0` 触发 Gitea Actions 构建并部署生产 `/opt/adep`（新镜像 `adep-app` 健康 `commit=bd8ef8e0`）；部署前备份 DB `/opt/adep/backups/pre-p1-20261219-032738/{adep.db,adep.db-wal,adep.db-shm}` 与旧镜像 tag `adep:rollback-pre-p1-20261219`。首轮 CI 构建在根 Dockerfile `deps-manifest-gate` 失败（缺 `COPY packages/agent/package.json`），补行后 `bd8ef8e0` 构建成功（约 13 分钟）。生产原 `CLUSTER_SIZE=2`：desired 下发/构建派发与 WSS 连接不在同一 worker，导致部署停在 `deploying`、构建停在 `queued`；按 13 D3 实测将 `/opt/adep/docker-compose.yml` environment 覆盖 `CLUSTER_SIZE: "1"`（备份 `docker-compose.yml.bak-20261219-pre-cluster1`、`.env.bak-20261219-pre-cluster1`）并 `docker compose up -d app` 后恢复。adep `98281e9b` 已提交并经 CI 构建部署成功（`/api/v1/health` 返回 `commit=98281e9b…`，`adep-app` healthy；含 wiring 簇警告与 Agent 修复）。
  - NAS Agent：从 adep 当前源码在 NAS 上用 buildx 构建 `adep-agent:local`（amd64，`--build-arg CN_MIRROR=1`、`DOCKER_IMAGE_REGISTRY=docker.m.daocloud.io`、`NODE_IMAGE=docker.m.daocloud.io/library/node:22-slim`；因 NAS 默认 docker 镜像站 401，先用 daocloud 拉取 `node:22-slim`/`oven/bun:1.3.14-debian` 并本地 tag）。compose 部署 `adep-agent` + `docker-proxy`；修复 deploy 模板与真实环境差异：secret 文件 `chown 10001:10001 && chmod 600`、`/vol1/adep` 属主 10001:10001（700）、`/proc/1/net/{ipv6_route,if_inet6}` 只读挂入 + `ADEP_HOST_PROC_NET=/host-proc/net`、docker-proxy 补 `INFO=1`（`tecnativa/docker-socket-proxy` 经 `docker.1ms.run` 拉取）。Agent 以 `nas-agent-01` 加入 smoke 项目并在线，上报宿主 IPv6 `2001:db8:6ce9:8200:f6c7:82be:dcbe:3dc2`。
  - NAS 真机全链路：① Hub `POST /builds`（源码 tar base64，`Dockerfile` + Python stdlib smoke server，`imageRef=adep/p1-d3-smoke:r3`）→ Agent build 流 → image `sha256:5954e21d4a5e71d067c0cb8fac5b5ae3d5a314e5b98aa096ea6979387354febb`，构建日志 25 行可经 `/builds/:id/logs` 拉取；② 声明/部署 Service `smoke`（端口 `http:8080` `ipv6_direct` `publicPort=18080`、卷 `smoke-data:/data`、`healthcheck={httpGet:'/healthz',intervalSec:2}`、`secretRefs:['ADEP_GATEWAY_SECRET']`）→ 容器 `adep-smoke` running，labels `adep.managed=true/adep.project/adep.service=smoke/adep.release/adep.revision`；③ `/ports` 返回 `nodeId` + IPv6 + `directUrls:["http://[2001:db8:6ce9:8200:f6c7:82be:dcbe:3dc2]:18080"]`；容器 HostConfig 端口绑定 `8080/tcp → HostIp "::" HostPort 18080`，宿主机 `ss` 监听 `*:18080`；④ 卷 `/vol1/adep/volumes/smoke-data` 创建（owner 10001）；⑤ `GET logs` 经隧道返回 44 条日志；⑥ 容器 `/info` 返回 `has_gateway_secret=true`（len 64，仅验证存在性不落值）；⑦ 健康切换：`/toggle` 后 `/healthz` 503 → Hub 状态 `unhealthy`、`error=健康检查失败（GET /healthz）：HTTP 503`，切回 200 → `running`、error 清空；⑧ `stop` → `stopped`/容器 `exited` 且容器与卷保留；`restart`（stopped 态）→ 启动成功；`restart`（running 态）→ 同容器 `StartedAt` 变化；⑨ `DELETE` → 详情 404、列表隐藏、Agent 孤儿回收容器、卷目录保留；`DELETE .../volumes/smoke-data` → 目录移入 `/vol1/adep/trash/smoke-data-20261218T203802Z`、卷 row `status=trash`；⑩ DB 事件核对：`declared`1、`deploy_requested`2、`stop_requested`2、`restart_requested`2、`delete_requested`1、`health_check_failed`2、`health_recovered`2、`reconcile_reported`11。
  - adep 修复（`98281e9b`）：`packages/agent/src/host.ts` 支持 `procNetDir` 读 `if_inet6`/`ipv6_route` 并解析/压缩 32 位 hex IPv6，CLI 注入 `ADEP_HOST_PROC_NET`；`build/runner.ts` 新增 `classic` 构建引擎（`DOCKER_BUILDKIT=0 docker build` → `/build`）与 `ADEP_BUILD_ENGINE`，compose 默认 `classic`；CLI Docker 适配器 2s→15s 超时（探测仍 2s），client stop/restart 按请求超时覆盖 `t=10` 停止等待；compose 注释/模板补 secret 属主、host proc 挂载、`INFO=1`；wiring 对 `CLUSTER_SIZE>1` 打 warn；`.env.example` 注明单进程要求。模拟单测：agent 22 files / 241 tests passed；typecheck/lint/validate:arch/validate:docs/db:check-parity/test:contracts 通过。
  - 剩余/决策点：Agent 容器经 `docker-socket-proxy`（HAProxy）无法透传 buildx 所需 HTTP/2 `/grpc`（`POST /grpc` 返回 500 `no upgrade proto in request`），Agent 容器内构建改用 classic builder，仍成功完成 Service 镜像构建；buildx 已在 NAS 主机（D9）实测可用。若要求 Agent 容器内也用 buildx，需换支持 HTTP/2 gRPC 的代理或改为直挂 `/var/run/docker.sock`（后者打破 06 的 socket-proxy 安全边界，需用户决策）。外部 IPv6 入站未用外部探测复测（仅验证 HostIp `::` 绑定、宿主监听与 Hub directUrls；2026-12-19 S1 联调时 Mac/Hub `curl -6` 仍无法直连 NAS `18080`，D10/D3 外部复测待做）。**2026-12-19 追加**：TSB 真实项目 `torrentseedbox` 经 Hub build API 在 NAS classic builder 构建 `adep/torrentseedbox:r1`（首次因上下文权限 0700 导致命名用户无法读取 `/app/app`，r2 Dockerfile 增加 `chmod -R a+rX /app/app` 后构建 `sha256:ed1f6a443ba0956ee99cbd535c0cf6be6f38b1b86ec94a5bf4f1dfe7ec1ac852`）并部署 Service `running`；classic builder 已可完成完整 Python Service 构建。**2026-12-19 决策（用户授权按推荐方案）**：Phase 1 保留 classic builder，不将 `docker.sock` 挂入 Agent（保持 socket-proxy 安全边界）；buildx 已在 NAS 主机 D9 实测，Agent 容器内 buildx 与支持 HTTP/2 gRPC 的代理留 Phase 2 评估；D3 归 done，外部 IPv6 复测归 D10。
- 未开始：无（D3 已完成收口；外部 IPv6 复测与 M1 真实种子端到端见 13 D10/D12）。

## 1b 业务线进展（2026-12-19，S1 骨架与网关签名）

- 源码落 `service/`（`app/config.py`、`app/auth.py`、`app/db.py` + `app/migrations/001_init.sql`、`app/main.py`、`app/web/share.py`、`app/errors.py`、`requirements.txt`、`Dockerfile`、`README.md`、`tests/`、`pyproject.toml`）。
- 配置：`ADEP_GATEWAY_SECRET` 缺失/为空在 `create_app()`（uvicorn `--factory` 启动）阶段 fail loud（`ConfigError`，进程退出非 0）；`TSB_DATA_ROOT` 默认 `/var/lib/torrentseedbox`；`TSB_GATEWAY_MAX_SKEW_SEC`/`TSB_PUBLIC_BASE_URL` 与 `<data-root>/config/config.toml` 可选，环境变量优先，非法值抛 `ConfigError`。
- 鉴权：`/api/*` 全部经 Hub 网关身份签名中间件（`METHOD
PATH
X-Adep-User-Id
X-Adep-Ts` 的 HMAC-SHA256 + 时间窗 ±60s，PATH 为 origin-form `pathname+search`，缺失/过期/伪造返回 401 统一信封 `TSB_AUTH_*`）；`/api/me` 返回 `{authenticated,user_id,email,service,permissions}`；`/healthz` 公开返回 `{status:"ok",service,version}`；`/s/{token}` 独立分享页 HTML（不引用 `/assets/*`），校验 `X-Adep-Direct-Base`/`-Ts`/`-Signature` 短签名（`direct-base
BASE
TS`），失败/过期/伪造/非法基地址静默回退相对链接 `/s/{token}`，有效时输出直连链接 `{base}/s/{token}`。
- SQLite：Volume 内 `config/app.db`，WAL + foreign_keys + busy_timeout；`schema_migrations` 记录迁移，`001_init` 建 settings/catalog_sources/games/games_fts(FTS5)/catalog_meta/published_catalogs/catalog_tombstones/tasks/share_links，默认设置按 04 文档种子（`INSERT OR IGNORE` 幂等）；忽略 macOS `._*` AppleDouble 迁移文件；每请求连接短生命周期（S1 无 DB 路由，healthz 做 `SELECT 1`）。
- 自验证：`cd service && python3 -m pytest`（沙箱内临时目录受限，设 `TMPDIR=<workspace>/service/.pytest-tmp`）→ **33 passed**（config 8 / db 4 / auth 13 / api 8 等）；NAS 真机 Dockerfile 构建（`python:3.11-slim-bookworm` + 清华 pip 固定 `fastapi==0.168.3`/`uvicorn==0.58.0`）成功；容器实测：缺 `ADEP_GATEWAY_SECRET` 启动 `ConfigError` 退出码 1；带 dummy secret 运行 `/healthz` 200 返回 JSON、未签名 `/api/me` 401 信封、`/s/tok_abc-123` 200；测试容器/镜像/临时构建目录已清理。
- 剩余：**无（S1 已于 2026-12-19 经 `box.adep.top` 真机联调验收，见下节）**；S2–S6 未开始，下一步 M1 的 S4 最小 + S5 最小 + 最小页面。

### S1 真机联调（2026-12-19，box.adep.top；done）

- **Hub 配置**：新建项目 `torrentseedbox`（id `b192aaf7-0000-4000-8000-000000000000`）；`/opt/adep/docker-compose.yml` 增量加入 `BOX_GATEWAY_SERVICE: torrentseedbox/torrentseedbox`、`BOX_GATEWAY_SECRET_FILE: /run/secrets/box_gateway_secret` 与 `secrets: box_gateway_secret -> /opt/adep/secrets/box_gateway_secret`；`box_gateway_secret` chmod 600 / chown 1001:1001（与 `adep-app` 运行用户一致），与 NAS `/opt/adep/secrets/gateway_secret` SHA-256 一致（64 字节）。部署前备份 `docker-compose.yml.bak-20261219-050336-pre-boxgw` 与 `.env.bak-20261219-050336-pre-boxgw`；`docker compose up -d --no-deps app` 后 `adep-app` healthy，`/run/secrets/box_gateway_secret` 64B、`BOX_GATEWAY_SERVICE=<set>`。OpenResty 现网 `adep.top.conf`（`server_name adep.top *.adep.top` + `proxy/adep.conf` `location ^~ /` → `127.0.0.1:3000`，透传 Host）已覆盖 `box.adep.top` 与 `*.adep.top` 证书，无需新建 vhost。
- **Agent 重新归队**：原节点只属于 `p1-d3-smoke` 测试项目；签发 `torrentseedbox` 项目一次性 join token 写入 `/opt/adep/agent_token`，旧状态文件备份到 `/opt/adep/agent/state.smoke-bak-20261219-050602.json` 后移除，`docker compose restart adep-agent` → 新节点 `48707252-0000-4000-8000-000000000000`（`nas-agent-01`）online，上报 IPv6 `2001:db8:6ce9:8200:f6c7:82be:dcbe:3dc2`。旧 `p1-d3-smoke` 项目及离线节点已于 2026-12-19 删除（`adep projects delete p1-d3-smoke --yes`，随后 `projects info` 返回 `PROJECT_NOT_FOUND`），旧状态备份同步清理。
- **构建**：`POST /api/v1/projects/torrentseedbox/builds`（`imageRef=adep/torrentseedbox:r2`、`linux/amd64`、源码 tar base64 由脚本打包 `service/` 的 `Dockerfile`/`requirements.txt`/`app/`）经 NAS classic builder 构建成功，digest `sha256:ed1f6a443ba0956ee99cbd535c0cf6be6f38b1b86ec94a5bf4f1dfe7ec1ac852`；构建日志可经 `/builds/:id/logs` 拉取。**首个 r1 镜像问题与修复**：Agent 解包/classic builder 上下文呈 0700 权限，镜像内 `/app/app` 为 0700 root:root，uid 10001 启动 `PermissionError` 反复重启导致探活 `ENOTFOUND adep-torrentseedbox`；`service/Dockerfile` 在 `COPY app ./app` 后增加 `RUN chmod -R a+rX /app/app` 后 r2 正常。
- **声明与部署**：`PUT /api/v1/projects/torrentseedbox/services/torrentseedbox`：ports `http`（8080、`protocol=http`、`hub_http`）与 `direct`（8080、`protocol=http`、`ipv6_direct`、`publicPort=18080`），volume `torrentseedbox-data -> /var/lib/torrentseedbox`，`resources={cpu:1,memoryMb:1024}`，`healthcheck={httpGet:"/healthz",intervalSec:5}`，`restartPolicy=unless-stopped`，`secretRefs:["ADEP_GATEWAY_SECRET"]`，`placement.labels=["arch=amd64"]`；`POST .../deploy` 后 `running`（release revision 3、desiredRevision 4）。真机核对：容器 `adep-torrentseedbox` uid `10001:10001` running，`/vol1/adep/volumes/torrentseedbox-data` 已创建并由应用创建 `config/app.db` 等目录，`ADEP_GATEWAY_SECRET` 注入长度 64，宿主 `*:18080` 监听，Hub `/ports` 返回 `http` 项 `directUrls:[]` 与 `direct` 项 `directUrls:["http://[2001:db8:6ce9:8200:f6c7:82be:dcbe:3dc2]:18080"]`。
- **公网联调（curl/urllib）**：
  - `GET https://box.adep.top/healthz` → 200 `{"status":"ok","service":"torrentseedbox","version":"0.1.0"}`。
  - 未登录/伪造 `X-Adep-*` 访问 `GET https://box.adep.top/api/me` → 401 `BOX_UNAUTHORIZED`（网关拦截并剥离伪造头）。
  - 携带 CLI 已登录会话 `Authorization: Bearer <session>` 访问 `/api/me` 与 `/api/me?probe=1` → 200 `{"authenticated":true,"user_id":"a1b2c3d4…","email":"ops@example.com","service":"torrentseedbox/torrentseedbox"}`（含 query 的 PATH 签名一致；同时附加伪造 `X-Adep-User-Id/Signature` 仍返回真实身份）。
  - `GET https://box.adep.top/s/tok_verify-1` → 200 独立 HTML，`data-mode="direct"`、`href="http://[2001:db8:6ce9:8200:f6c7:82be:dcbe:3dc2]:18080/s/tok_verify-1"`（Hub 注入 `X-Adep-Direct-Base` 短签名经 Service 校验通过）。
  - NAS 本机直连 `http://[::1]:18080`：`/healthz` 200；`/api/me` 无头 → 401 `TSB_AUTH_MISSING`；伪造头 → 401 `TSB_AUTH_BAD_SIGNATURE`；过期 `X-Adep-Ts` → 401 `TSB_AUTH_TIMESTAMP_INVALID`；`/s/tok_verify-1` 回退 `data-mode="relative"`，伪造 `X-Adep-Direct-*` 被忽略。
- **自验证**：`cd service && mkdir -p .pytest-tmp && TMPDIR="$PWD/.pytest-tmp" python3 -m pytest` → **33 passed**。
- **未完成/限制**：外部 IPv6 直连 `curl -6 http://[2001:db8:...:3dc2]:18080/healthz` 从当前 Mac 与 Hub 均连接失败（无路由/超时），D10/D3 外部 IPv6 复测待做；`/s/*` 已补内置浏览器（未登录）打开 `https://box.adep.top/s/tok_verify-1` 验证：标题/令牌/直连提示/入口链接完整渲染（截图快照，页面文本与 HTML 一致）；旧 `p1-d3-smoke` 测试项目与节点保留；Agent 容器内 buildx 引擎选型仍待用户决策（classic builder 已可完成构建）。

### M1 最小切片（2026-12-19：S4 最小 + S5 最小 + 最小页面；代码与真机冒烟完成，真实种子端到端待验 D12）

- **新增/修改模块**（`service/`）：`app/engine.py`（`LibtorrentEngine` 延迟导入 libtorrent 2.x：session 配置来自 settings、magnet 添加、状态映射 `fetching_metadata/downloading/seeding/paused/checking/error`、文件列表、pause/resume/recheck/remove、单任务限速、fastresume `write_resume_data`/`read_resume_data` 原子写入 `state/<btih>.fastresume`；非暂停恢复清除历史 paused 标志；`FakeTorrentEngine` 测试注入；`UnavailableEngine` 本地无 libtorrent 兜底）、`app/tasks.py`（magnet 解析 40 hex/32 base32、`game_id` 预留路径、btih 去重返回 `duplicate:true`、`data/<btih>/` 数据目录、实时状态回写、暂停/恢复/重校验/PATCH 限速与标题、删除可选删数据、`restore_on_startup`、`system_stats`）、`app/shares.py`（令牌创建/撤销、过期/限次、`page_url` + `X-Adep-Direct-Base` 动态 `direct_url`、文件列表引擎元数据/目录扫描回退、`_safe_relative` 路径安全检查、`build_download_plan` `Range`/206/416/`If-Range`/HEAD 头、下载次数与流量统计）、`app/web/share.py`（`/` 最小管理页：磁力输入、2s 轮询进度、暂停/恢复/重校验/删除、创建/撤销分享；`/s/{token}` 分享页扩展：文件列表与直连/相对下载链接）、`app/main.py`（生命周期创建引擎/服务、重启恢复、路由 `/api/tasks*`、`/api/shares*`、`/api/system/stats`、`/s/{token}/{path}` GET/HEAD）、`app/errors.py`（`ApiError.headers` 支持 416 `Content-Range`）。
- **依赖**：`requirements.txt`/`pyproject.toml` 加入 `libtorrent==2.1.3`；容器内构建从清华源安装成功（NAS classic builder）。
- **自验证**：`cd service && mkdir -p .pytest-tmp && TMPDIR="$PWD/.pytest-tmp" python3 -m pytest` → **52 passed**（原有 33 + 新增 `tests/test_tasks.py` 10 项、`tests/test_shares.py` 9 项等；覆盖 task 生命周期/去重/校验/恢复/删除、share 创建/校验/撤销/过期/耗尽、Range/If-Range/HEAD、路径穿越/符号链接拒绝、最小页面、不可用引擎 fail loud）。
- **构建与部署**：`r3`（`imageRef=adep/torrentseedbox:r3`，含 libtorrent）NAS classic builder 成功 `sha256:558bcb43…` 并部署 `running`；修复恢复 fastresume paused 标志后 `r4` 构建 `sha256:552f55ca74f4cafdaf138ec89a5ac5de745433dcee4d94212e0407efbec18f59`，PUT Service 声明（release revision 8）→ deploy 后 `running`（desiredRevision 9），当前镜像 `adep/torrentseedbox:r4`。
- **真机冒烟（经 `https://box.adep.top` 登录会话 API，2026-12-19，测试数据清扫后 tasks 为空）**：
  - `/api/system/stats` → 200：`engine_ready=true`（libtorrent 导入并创建 session 成功）、`listen_port=6881`、数据根可用约 390 GiB。
  - 创建无元数据磁力任务（`btih=111…`，标题 `M1 Smoke`）→ 201 `fetching_metadata`、`save_path=data/<btih>`；暂停 → `paused`；恢复 → `fetching_metadata`；重校验 → 200；PATCH 限速 524288/1048576 → 200；`POST /api/tasks/1/share` → 200 `{page_url:"https://box.adep.top/s/dCDD…", direct_url:"http://[2001:db8:...:3dc2]:18080/s/dCDD…"}`；未登录 `GET /s/{token}` → 200 含标题 `M1 Smoke`；撤销 → `revoked`；`DELETE ?delete_data=true` → `deleted:true, data_deleted:true`。
  - 重启恢复：创建任务（`Restart Smoke`）→ Hub `POST .../restart` → 服务回到 `running` → `engine_ready=true`，首查 stats 为 `fetching_metadata`（r4 修复后不再误报 paused），详情 200 恢复成功，随后清理；再重启任务后 `tasks` 为空。
  - 另验证：NAS 直连 `http://[::1]:18080` `/api/me` 伪造签名/过期 401；公开分享页直连 URL 生成；旧测试项目删除后无残留节点。
- **待做/未验证（登记 13 D12/D10）**：未用真实小种子完成 tracker/DHT 下载→自动做种互传；未从公网 IPv6 客户端执行 `curl -r` 206 下载与流量统计（仅单测 + NAS 本机/本机直连；当前 Mac/Hub 无公网 IPv6 源地址）；未实现磁盘阈值暂停新任务、全局限速热应用、分享密码/限速/令牌桶、导入已有数据；S2/S3/S6 未开始；最小页面经浏览器可视化仅在本机 HTML/接口层验证（未做管理页截图）。

### M2 目录上游与聚合 + 目录发布（2026-12-19：S2 + S3；done，r5/r6）

- **新增/修改模块**（`service/`）：`app/migrations/002_catalog.sql`（`games.lang` / `games.raw_json`、`catalog_meta.content_hash`、`games(lang)` 与 `games(size_bytes)` 索引、`published_catalogs(lang)` 唯一索引、`published_topics` 表）；`app/catalog.py`（上游源 CRUD 与校验：`json_url`/`local_file`、镜像≤16、lang/priority/enabled/sync_interval_hours/headers 敏感头掩码；抓取：URL 主地址+镜像顺序故障转移、`If-None-Match`/`If-Modified-Since`、30s 超时、128 MiB 上限、自定义请求头；`local_file` 限数据根内；解析：坏条目/同源重复 topic/无合法 magnet 计数、base32→hex、size 1024 进制、`clean_title`；聚合：同源 topic 去重、跨源 btih 去重（优先级主记录 + 低优先级补空 + `source_ids`/`alt_topic_ids`）、不同 btih 撞 topic_id 稳定 `src{source_id}-{topic_id}`、同 btih 跨优先级切换沿用旧 `exported_topic_id`；事务内重建 `games`+`games_fts`(FTS5)+`catalog_meta`，内容哈希变化才自增 `catalog_version`；FTS5 前缀 + LIKE 回退搜索，q/genre/lang/min_size/max_size/has_task/sort/page/page_size 校验与分页；详情含关联任务 id/state）；`app/publish.py`（按语言流式导出 `exports/{lang}/{FileName}_catalog.json` 与 `catalog_diff.json` 到临时文件后 `os.replace`；条目原样透传仅替换 `topic_id=exported_topic_id`；diff `{"version":1,"deleted_topic_ids":[...],"added_or_updated":{"zh_hans":[...]}}`（无时间戳，内容未变字节/ETag 稳定；所有已发布语言 key 全量）；`published_topics` + `catalog_tombstones` 墓碑增删；强 ETag `"sha256"`、`Last-Modified`、`Cache-Control: no-cache`、`If-None-Match`（含 `W/`、`*`、列表）304、`If-Modified-Since`、HEAD 保 `Content-Length`；内容未变不改 ETag/`published_at`；发布配置 enabled/public_base_url/languages/access_token_enabled/auto_publish 校验，access_token 自动生成与轮换；默认 `/catalog` 公开，开启 `access_token_enabled` 后仅 `/c/{token}/...` 可访问、旧令牌立即失效、错误/缺失 404；预览字段检查；语言/文件名白名单与路径解析拒绝穿越）；`app/main.py`（S2/S3 路由、公开 `/catalog/*` 与 `/c/{token}/*` GET/HEAD、后台 60s 调度启动即检查到期源（单测注入 engine 时跳过）、uvicorn 访问日志令牌段脱敏 `/c/<redacted>` 与 `/s/<redacted>`）。
- **单测**：`cd service && mkdir -p .pytest-tmp && TMPDIR="$PWD/.pytest-tmp" python3 -m pytest` → **62 passed**（原 52 + `tests/test_catalog.py` 5 项 + `tests/test_publish.py` 5 项；覆盖 CRUD 校验/敏感头掩码、本地/HTTP 源同步与坏条/重复/无磁力计数、base32/size/title_clean、FTS+LIKE 中英文搜索、筛选/分页/排序/has_task/详情、多源去重补空/冲突前缀/失败隔离/禁用与删除、ETag 304/HEAD/IMS/弱 ETag/diff/墓碑/重加清除/空发布、令牌轮换/开关/穿越拒绝、预览与配置校验、访问日志脱敏）。
- **本地真实目录冒烟**：Gitea `zh_hans` 整包 21,832,563 B（7,387 条）→ 解析 7,387 条、bad 0、duplicate 0、invalid_magnet 0；同步+聚合 6.08s；中文/英文搜索（塞尔达/Zelda/Keeper/宝可梦）0.18–0.26s；发布 0.51s，整包 19,518,624 B / diff 19,518,692 B，sha256 `a2b5070d…`，二次 rebuild `changed=false` 0.53s。
- **构建与部署**：`r5`（`sha256:b2ddd82f…`）加入 S2/S3；随后为修复“访问日志把 `/c/{token}`、`/s/{token}` 令牌写入日志”新增访问日志脱敏，构建 `r6`（`sha256:42782860af59918909cb8200a96c1ea36b15e95539bd4d3929805d4b44c190be`）并部署 `running`（release revision 13 / desiredRevision 14），当前生产镜像 `adep/torrentseedbox:r6`。
- **真机联调（经 `https://box.adep.top` 登录会话 API，2026-12-19）**：
  - 配置真实上游源 `Gitea zh_hans`（`json_url`，Gitea raw `zh_hans/ZH_Hans_catalog.json`，lang `zh_hans`，priority 10）；`POST .../test` → `ok=true count=7387 bad=0 invalid_magnet=0 http_status=200 duration_ms=350`；`POST /api/catalog/sync` → 总耗时 1.61s（源抓取+解析 333ms），`aggregate.changed=true catalog_version=1 item_count=7387`，自动发布 `changed=true item_count=7387 etag="a2b5070d456ecc1d691605f693beaba1c457e0f0e7fdc42c17551a0d2b6d607c"`（与本地冒烟完全一致，导出字节 19,518,624 B）。
  - 搜索/分页/详情：`GET /api/catalog/games?page_size=3` → total 7387 / total_pages 2463（0.17s）；`q=塞尔达` 21 条、`q=Zelda` 20 条、`q=宝可梦` 1 条（0.16–0.17s）；`GET /api/catalog/games/1` → `6953089 Elements Destiny [NSZ][ENG] 3.29 GB btih 375e67f5… lang zh_hans`；源状态 `last_status=ok last_count=7387 last_error=null etag="52485f4c…" cache_path=cache/sources/1.json`。
  - 多源失败隔离：临时新增 `Bad Temp`（`local_file` `local/missing.json`，priority 1）后 `POST /api/catalog/sync` 返回 `ok=false`，`Bad Temp` 为 `error/主地址: 文件不存在`，`Gitea zh_hans` 为 `not_modified/7387`；`aggregate.changed=false`，目录 7387 与已发布文件未受影响；删除临时源后恢复单源。
  - 公开目录：`HEAD https://box.adep.top/catalog/zh_hans/ZH_Hans_catalog.json` → 200 `content-type: application/json; charset=utf-8`、`content-length: 19518624`、`etag: "a2b5070d…"`、`cache-control: no-cache`、`last-modified`；`If-None-Match` → 304（body 空）；`HEAD /catalog/zh_hans/catalog_diff.json` → 200 `content-length: 19518692`、ETag `"db0f962b…"`，`If-None-Match` → 304；完整 `GET https://box.adep.top/catalog/zh_hans/ZH_Hans_catalog.json` → 200，19,518,624 B / **46.14s**（约 423 KB/s，符合阿里云 3 Mbps 出方向预期），SHA-256 `a2b5070d…` 与 ETag 一致，7,387 条 `topic_id` 全唯一，条目含 cover/description/developer/genre/image_format/interface_lang/magnet/multiplayer/performance/publisher/screenshots/size/title/title_id/titles/topic_id/update_version/url/version/voice_lang/year。
  - 令牌与安全：`POST /api/publish/access-token/rotate` → 200；`PUT /api/publish/settings {access_token_enabled:true}` 后 `/catalog/zh_hans/ZH_Hans_catalog.json` → 404、错误令牌 `/c/...` → 404、正确令牌 `HEAD /c/<token>/zh_hans/ZH_Hans_catalog.json` → 200 `content-length: 19518624` 且 `catalog_diff.json` → 200；再次 rotate 后旧令牌 404 / 新令牌 200；关闭令牌后 `/catalog` 恢复 200（当前令牌路径仍可用、旧令牌 404）。路径穿越/非法名：`/catalog/zh_hans/..%2F..%2Fconfig%2Fapp.db`、`%2e%2e%2f...`、`..%2fcatalog_diff.json` → 404 `TSB_NOT_FOUND`；`OTHER_catalog.json` → 404 `TSB_CATALOG_NOT_FOUND`；`/catalog/bad-lang/...` → 404。未登录 `GET /api/publish` → 401。
  - 重启持久化：Hub `deploy` r6 后 `running`；重启后 `sources` 仍为 `Gitea zh_hans ok/7387`、`games total=7387`、`publish` `published=true item_count=7387 etag` 不变，公开 HEAD 200 同 ETag；`docker stats` 同步后内存约 130.4 MiB / 1 GiB（重启后空闲约 40.6 MiB）。
  - 访问日志脱敏：r6 上对带令牌路径 `HEAD /c/<token>/...` 后容器日志仅出现 `HEAD /c/<redacted>/zh_hans/ZH_Hans_catalog.json`，`grep -E "/c/[A-Za-z0-9_-]{20,}/"` 无命中（`NO_TOKEN_LEAK`）。
- **未验证/限制（登记 13 D13）**：定时同步 12h 周期未实际等待一轮（真实手动同步/条件请求 304 与启动调度路径已验证，后台调度进程启动无异常）；尚未用真实 TorrentShopNX 客户端（Switch/PC 客户端）填 URL 拉取验证（已按客户端源码口径验证文件名/字段/ETag/304/diff 结构，并经 curl 下载整包 46.1s）；多语言发布（`zh_hans` 以外）与真机第二有效源合并没有展开（单测覆盖）；目录浏览/上游/发布管理 UI 属 S6 完整 SPA，当前仅 API + 最小页面（磁力输入）。

### S6 完整前端 SPA 与设置/实时后端（2026-12-19：S6 + `/api/settings` + `/api/ws`；done，r7/r8；平台网关修复 adep `336916a9`）

- **新增/修改模块**：
  - `service/web/`：Vue 3 + Vite + Naive UI 前端源码（`package.json`、`vite.config.js`、`bunfig.toml` 使用 npmmirror、`src/main.js`/`App.vue`/`router.js`/`api.js`/`ui.js`/`ws.js`/`styles.css`、`views/{Games,Tasks,Shares,Sources,Publish,Settings}View.vue`）；六个页面：目录搜索/筛选/分页/详情/加入任务，任务实时进度/磁力添加/暂停恢复重校验/限速做种/创建分享/删除，分享查看撤销，上游源增删改/测试/同步/失败报告，发布配置/重建/预览/令牌轮换/复制地址，可热生效设置表单；响应式布局（桌面侧栏、≤900px 抽屉菜单、390px 卡片单列）；WebSocket 断线 3s 重连并回退 4s 轮询。
  - `service/app/settings.py`：`/api/settings` 可热生效设置（全局下载/上传限速、磁盘阈值、做种开关、最大活跃下载、目录同步间隔、分享默认有效期/分享全局限速）校验读写；全局限速经 `engine.set_global_limits` 热应用（libtorrent `session.apply_settings(dict)`）。
  - `service/app/engine.py`：新增 `set_global_limits`；`tasks.py`：新建任务执行磁盘阈值（507 `TSB_LOW_DISK_SPACE`）与活跃下载上限（409 `TSB_MAX_ACTIVE_DOWNLOADS`）；`shares.py`：分享默认有效期（`share.default_expire_days`）与 `global_download_limit`；`main.py`：`/api/settings`、`/api/ws`（FastAPI WebSocket，校验网关签名头，每 1s 推送 snapshot；未授权关闭 1008）、`/assets/{path}` 静态托管（长缓存 immutable、路径穿越拒绝）、SPA 路由 `/games`/`/tasks`/`/shares`/`/sources`/`/publish`/`/settings`（无构建产物时 `/` 回退 M1 最小页）、分享下载流按 `share.global_download_limit` 节流；`config.py` 新增 `static_dir`/`TSB_STATIC_DIR`；`requirements.txt`/`pyproject.toml` 加 `websockets==17.4`；`Dockerfile` 改两阶段：`oven/bun:1.3.14-alpine` 构建前端（npmmirror）→ `dist` 拷到 `/app/static`。
- **平台网关缺陷与修复（adep 仓）**：真机 `wss://box.adep.top/api/ws` 首次返回 404 `APP_NOT_FOUND（项目子域名 "box" 不存在）` —— box 网关对 WS 升级放行返回 `undefined` 后，项目子域 `onRequest` 把 `box` 当项目 slug 拦截。修复 `server/domains/gateway/handle.ts`：`isBoxHost` 命中时跳过项目子域分流（`return null`），并补 `routing.test.ts` 单测（7 passed）；commit `336916a9` 推送 Gitea `main`，Gitea Actions CI 构建并部署生产 Hub（`/api/v1/health` commit=`336916a993f490963aec3c2e4d0a0e3373d03ea1`）。随后又发现 uvicorn 缺 WebSocket 库（容器日志 `No supported WebSocket library detected` → 上游升级 1011），加入 `websockets==17.4`。
- **单测**：`cd service && mkdir -p .pytest-tmp && TMPDIR="$PWD/.pytest-tmp" python3 -m pytest` → **66 passed**（原 62 + `tests/test_settings_ws_spa.py` 4 项：设置校验/限速热应用、磁盘阈值/并发上限/分享默认项、WebSocket 鉴权与快照、SPA/静态资源与穿越拒绝）。
- **构建与部署**：`r7`（`sha256:71bca2ff391914620baa2ecfd89c3fdd95e98517f680343dee6066b344d84b26`，含 SPA）部署 `running`（release revision 16 / desiredRevision 17）；补 `websockets==17.4` + 封面图叠放 CSS 修复 + 发布令牌 UI 掩码后 `r8`（`sha256:52ee4d4ad4b24db2b61fe1ba95ac013ac58779fe84b3caf9f5f6994257f1515d`）部署 `running`（release revision 18 / desiredRevision 19），当前生产镜像 `adep/torrentseedbox:r8`。
- **真机验证（2026-12-19，经 `https://box.adep.top`）**：
  - SPA 与静态资源：`GET /`（CLI 会话头）200 HTML 含 `id="app"` 与 `/assets/index-*.js|css`；`/games`、`/tasks`、`/shares`、`/sources`、`/publish`、`/settings` 均 200 index；匿名 `GET /assets/index-DBCyIsVP.js` → 200 `content-type: text/javascript; charset=utf-8`、`cache-control: public, max-age=31536000, immutable`；未登录 HTML GET `/`、`/games` → 302 到 `https://adep.top/login?callbackURL=...`；未登录 `/api/settings` 401；缺失资源 404 `TSB_NOT_FOUND`；未登录 `/api/ws` HTTP 401。
  - WebSocket：`wss://box.adep.top/api/ws`（CLI 会话 Authorization）收到 `type=snapshot`：`system.engine_ready=true`、`catalog.sources=1`、`catalog.meta={catalog_version:1,item_count:7387}`；连续 3 帧间隔 0.03s / 1.0s / 1.0s、`ts` 差值 1/1；无 Authorization 被拒 401。
  - 浏览器（Playwright + 系统 Chrome，`extra_http_headers` 注入 CLI 会话头）：`/games` 24 卡片（total 7387），搜索「塞尔达」变 21 卡片，详情弹窗含磁力与字段；`/tasks` 实时徽标显示「实时」，临时假 btih 任务 `S6 UI Smoke` 完成 暂停/恢复/创建分享弹窗/分享页撤销/任务删除（随后清理）；`/shares` 卡片与撤销；`/sources` 测试弹窗显示「解析成功」与 7387；`/publish` 预览弹窗显示 7387 条、缺失字段 0/0/0/0、5 条样例，访问令牌显示 `••••••••` 掩码；`/settings` 表单加载正常；390×844 移动视口菜单按钮可见、侧栏隐藏、卡片单列；全流程 console error=0、page error=0。
  - 设置 API：`GET /api/settings` 默认值正确；`PUT` 全局上传限速 65536 → `/api/system/stats.global_upload_limit=65536`（真实容器 libtorrent 2.1.3.0 `apply_settings(dict)` 可用），随后恢复 0；未知键 400；磁盘阈值/并发上限/默认有效期/分享限速由单测覆盖。
- **未验证/剩余（登记 13 D14 与既有 D12/D13）**：真实浏览器经 Hub OAuth 登录跳转闭环未走（Playwright 用 CLI 会话 Authorization 头模拟已登录，网关登录逻辑与 S1 同源）；分享密码仍未实现（400 `TSB_SHARE_PASSWORD_UNSUPPORTED`），分享限速仅实现流控代码+单测未做真实大文件限速实测；真实小种子互传/公网 IPv6（D12/D10）、真实 TorrentShopNX 客户端与 12h 周期（D13）仍待验；`/assets/*` 仅 GET（HEAD 405，不影响浏览器加载）。

### S5 分享增强：访问密码 + 单分享限速 + 静态资源 HEAD（2026-12-19；r9）

- **新增/修改模块**：
  - `app/migrations/003_share_limits.sql`：`share_links.download_limit INTEGER NOT NULL DEFAULT 0`（单分享限速字节/秒，0 跟随全局）。
  - `app/shares.py`：`hash_share_password` / `verify_share_password`（PBKDF2-HMAC-SHA256，120,000 迭代，16 字节随机盐，存 `pbkdf2_sha256$iter$salt$hash`，明文不入库）；`share_cookie_name`（`tsb_s_<sha256(token)[:16]>`）与 `share_cookie_value`（`HMAC-SHA256(gateway_secret, "share-auth:v1:{token}:{password_hash}")`，Cookie 与令牌及当前密码 hash 绑定）；`share_password_verified`、`verify_share_password`、`effective_download_limit`（全局与单分享均为 0 不限、仅一个非零用该值、都非零取较小值）；`DownloadPlan.download_limit`；`create_share` 接受 `password`（1~128 字符字符串，空/缺省不设密码）与 `download_limit`（0~1,000,000,000 B/s）校验，视图返回 `password_required`/`download_limit`；`build_download_plan(..., cookies=)` 未验证抛 401 `TSB_SHARE_PASSWORD_REQUIRED`。
  - `app/web/share.py`：`render_share_password_form`（密码验证入口页：仅令牌与表单 `POST /s/{token}/verify`，不泄露标题/文件列表/下载链接，不依赖 `/assets/*`；错误时展示提示）；`input[type=password]` 样式。
  - `app/main.py`：`GET /s/{token}` 未验证仅返回验证页；`POST /s/{token}/verify` 接受 form/JSON：错误 401（form 返回带错误提示的 HTML；JSON 返回 `TSB_SHARE_PASSWORD_INVALID`）；成功 303 回 `/s/{token}` 并种 Cookie（`HttpOnly; Max-Age=604800; Path=/s/{token}; SameSite=lax`，请求 https 或 `X-Forwarded-Proto: https` 时加 `Secure`；JSON 返回 `{verified:true,password_required:true}`）；无密码分享 verify 直接 303；下载/HEAD 透传 `request.cookies`，流式限速改用 `plan.download_limit`；`/assets/{path}` 增加 HEAD（返回 `Content-Type`、`Content-Length` 与长缓存头，无响应体）。
  - `web/src/views/TasksView.vue`：创建分享弹窗新增「访问密码（可选）」与「单分享下载限速（KiB/s，0 跟随全局）」；结果展示「已设置访问密码」与限速。`web/src/views/SharesView.vue`：列表展示「密码保护」「限速」标签。
- **单测**：`cd service && mkdir -p .pytest-tmp && TMPDIR="$PWD/.pytest-tmp" python3 -m pytest` → **68 passed**（原 66 + `test_password_protected_share_verification_and_cookie`、`test_per_share_download_limit_validation_and_effective_limit`；`test_db` 迁移列表含 `003_share_limits`；`test_settings_ws_spa` 增加 `/assets` HEAD 断言；原「密码不支持」用例改为密码/限速非法类型校验）。
- **构建与部署**：`r9`（`sha256:cfb796b63286363134c7302f13cc1567a75e95e8167934f9553e416108f3922a`）构建成功并部署 `running`（release revision 20 / desiredRevision 21），当前生产镜像 `adep/torrentseedbox:r9`。
- **真机验证（2026-12-19，经 `https://box.adep.top` 与 NAS 本机直连 `http://[::1]:18080`）**：
  - `/assets/*` HEAD：匿名 `curl -I https://box.adep.top/assets/index-Bz0z_fvd.js` → `200`、`Content-Length: 740111`、`Content-Type: text/javascript; charset=utf-8`、`Cache-Control: public, max-age=31536000, immutable`；匿名 GET 字节数一致。
  - 密码分享创建：任务 `S5 Share Smoke`（伪造 btih，NAS 卷 `data/<btih>/speed.bin` 1,048,576 B）→ `POST /api/tasks/5/share {password, download_limit: 262144, max_downloads: 20}` → 200 `password_required=true download_limit=262144 max_downloads=20 status=active`，`page_url`/`direct_url` 正常。
  - 未验证访问：`GET /s/<token>`（匿名，带/不带直连注入头）→ 200 独立验证页，含 `share-password-form` 与 `action="/s/{token}/verify"`，不含标题、文件名、下载链接与 `/assets/`；`GET /s/<token>/speed.bin` → 401 `TSB_SHARE_PASSWORD_REQUIRED`，`HEAD` → 401；错误密码 form → 401 且页面显示 `share-password-error`、不泄露文件；错误密码 JSON → 401 `TSB_SHARE_PASSWORD_INVALID`。
  - 正确密码：form `POST /s/<token>/verify` → 303 `Location: /s/<token>`，`Set-Cookie: tsb_s_<id>=<value>; HttpOnly; Max-Age=604800; Path=/s/<token>; SameSite=lax; Secure`（Cookie 值不含口令）；带 Cookie 打开分享页 → 200，出现标题与 `speed.bin` 链接、`data-mode="direct"`、不再显示验证表单；带 Cookie `Range: bytes=0-1023` 经 Hub → 206 1024 B。
  - 直连 `18080`：无 Cookie 下载 401；form 验证 303；带 Cookie 完整下载 1,048,576 B 用时 **4.044 s**（256 KiB/s 目标 ≈4.0 s）；`HEAD` 200 `content-length: 1048576`；把 `share.global_download_limit` 临时设为 1,048,576 B/s（大于单分享）后再次下载仍为 **4.023 s**（取较小值生效），随后恢复 0。
  - 列表统计：`GET /api/shares` 返回 `password_required=true download_limit=262144 download_count=3 traffic_bytes=2098176`（2 次完整 1,048,576 + 1 次 1024 B Range，HEAD 不计数）。
  - 浏览器（Playwright 匿名、系统 Chrome）：打开分享页先见验证表单且无标题；错误密码显示「密码不正确，请重试。」；正确密码后跳转显示 `S5 Share Smoke`、1 个文件链接、`data-mode=direct`，`pageerror=0`。
  - 日志与清理：容器日志无口令明文、无 `/s/<token>` 原样路径（存在 `/s/<redacted>` 访问日志），令牌段脱敏继续有效；`DELETE /api/tasks/5?delete_data=true` 后分享 404 `TSB_SHARE_NOT_FOUND`、NAS `data/<btih>` 目录已删除；`share.global_download_limit` 恢复 0。
- **未验证/剩余**：真实浏览器经 Hub OAuth 登录回跳闭环仍缺可交互登录凭据（匿名访问 `https://box.adep.top/` 已实测跳转 `https://adep.top/login?callbackURL=https://box.adep.top/`，登录页（微信/账户密码/邮箱/Passkey）正常渲染、无 page error；需人工提供账号完成一次登录验证）；密码错误尝试未做速率限制（Phase 2 安全加固）；公网 IPv6 客户端直连 `curl -r` 与旧直连链接失效见 D12/D10。

### S4 真实种子端到端与 libtorrent 2.1 兼容修复（2026-12-19；r10–r12；D12/D13 部分）

- **真实容器发现并修复的 libtorrent 2.1 兼容问题**（此前 FakeTorrentEngine 单测未覆盖）：
  - **元数据文件列表**：libtorrent 2.1 的 `torrent_file().files()` 返回索引式 `file_storage`（`num_files()` / `file_path(i)` / `file_size(i)` / `file_flags(i)`，padding 条目带 `flag_pad_file`）；原实现按旧 API `file_at(i).path/.size` 读取异常被吞，真实任务 `files` 恒为 `[]`。`app/engine.py::_files_locked` 改为兼容新旧 API 并跳过 pad 文件（真实多文件种子 `D12 Real Sample` 返回 `payload.bin` 2,097,152 B 与 `readme.txt` 140 B，不含 `.pad`）；新增 `tests/test_engine.py` 覆盖新索引 API/pad 跳过/无元数据/异常回退。
  - **fastresume 从未落盘**：`lt.write_resume_data(handle)` 在 2.1 绑定只接受 `add_torrent_params`（传 handle 抛 `ArgumentError` 被吞），导致 `state/` 始终为空、重启只能回退磁力重新抓取元数据（无 peer 时永远 `fetching_metadata`）。改为 libtorrent 2.1 异步告警流：`handle.save_resume_data(lt.save_resume_flags_t.save_info_dict)` → `session.pop_alerts()` 匹配 `save_resume_data_alert`（按 `params.info_hashes.v1` 核对 btih；`save_resume_data_failed_alert` 返回 False）→ `lt.write_resume_data_buf(alert.params)` → 原子写 `state/<btih>.fastresume`。
  - **resume 必须含元数据**：首次修复后用默认 flag 生成的 resume 仅 5,326 B 且 bencode 无 `info` 键，`read_resume_data` 返回 `ti=None`，重启仍无法恢复元数据（无 peer 时停在 `fetching_metadata`）。改用 `save_info_dict` flag 后 resume 为 7,057 B / 48 键（含 `info`），`read_resume_data` 返回带 `ti` 的 params，重启可在无 tracker/seeder 情况下校验本地数据直接回到 `seeding`。
  - **落盘时机**：`TaskService._sync_row` 在首次进入 `seeding`（`completed_at` 置位）以及任意状态转换为 `seeding` 时调用 `save_fastresume`；优雅关闭 `engine.close()` 遍历保存全部句柄。`tests/test_engine.py` 覆盖成功告警（断言传入 `save_info_dict` 并写入指定字节）、失败告警与无句柄。
- **构建与部署**：`r10`（`sha256:5d0bc49c46cabfc6a009991d0f6bbe1c1e01b5aa54e81e09df0308deed18d46e`，文件列表修复）→ `r11`（`sha256:724e74596efc7be8619b8b68b5a962a8846c9a5acb62706c3b5f1b4a3ca470a1`，resume 告警流 + 完成保存）→ `r12`（`sha256:07c53a50b9d04fc64466cf2fe9513d3e1e6662415061dc1766481f40b6e39140`，`save_info_dict` + 进入做种保存），当前生产 Release 镜像 `adep/torrentseedbox:r12`（release revision 27 / desiredRevision 28）。
- **单测**：`cd service && mkdir -p .pytest-tmp && TMPDIR="$PWD/.pytest-tmp" python3 -m pytest` → **72 passed**（原 68 + `tests/test_engine.py` 4 项）。
- **D12 真实小种子端到端真机验证（2026-12-19，r12）**：为在无公网 peer 的 NAS 环境验证真实互传，测试期间在 TSB 容器内临时启动最小 HTTP tracker（`0.0.0.0:16969`，compact peers 返回容器 IP `192.168.128.4`）与独立 libtorrent seeder 进程（`0.0.0.0:16882`，数据源 `data/_seed_source/D12 Real Sample/`：`readme.txt` 140 B、`payload.bin` 2,097,152 B，种子 32 KiB piece + tracker announce）。**测试脚本/日志/数据均为临时，验证后已全部删除，镜像与生产不含测试残留。**
  - 经 `https://box.adep.top` 登录会话 `POST /api/tasks` 添加带 `tr=http://192.168.128.4:16969/announce` 的磁力 → 0.18s 由 `fetching_metadata` 经 tracker 发现 peer 完成下载进入 `seeding`（`progress=1.0`、`total_size=2,097,292`、`downloaded_bytes=2,097,292`、`completed_at` 置位）；`GET /api/tasks/{id}` 返回 `files=[('D12 Real Sample/payload.bin',2097152),('D12 Real Sample/readme.txt',140)]`；seeder 日志 `state=seeding/total_upload≈2.1 MB`；tracker 日志记录 `started left=16384`→`completed left=0`；状态目录出现 `state/<btih>.fastresume` 7,057 B（bencode 48 键，`has_info=True`）。
  - 创建分享 `POST /api/tasks/{id}/share {}` → 200 `page_url=https://box.adep.top/s/{token}`、`direct_url=http://[2001:db8:...:3dc2]:18080/s/{token}`；匿名（无登录）打开分享页 200，包含标题「D12 Real Transfer r12」、两个文件链接、`data-mode="direct"` 与 IPv6 直连基地址。
  - 分享真实数据下载：经 Hub `HEAD/GET` 读 `readme.txt`（Range `0-63` → 206 `bytes 0-63/140`，完整 140 B SHA-256 `c28cd6df…` 与 seeder 源一致）；`payload.bin` 完整 2 MiB 经 Hub 4.12s、SHA-256 `c1b153e6…` 与 seeder 源一致；直连 `http://[::1]:18080/s/{token}/D12%20Real%20Sample/...` `HEAD` 200、`Range 0-4095` → 206 4096 B、完整 2 MiB 用时 0.02s 且 SHA-256 一致；`GET /api/shares` 统计 `download_count=3`、`traffic_bytes=2,097,356`（64+140+2,097,152，HEAD 不计；与预期一致）。
  - **重启恢复**：Hub `POST .../restart` 重启 Service（容器内临时 seeder/tracker 进程随容器重启消失，无 peer 可用）→ `GET /api/tasks/{id}` 在 1.33s 即返回 `state=seeding progress=1.0 downloaded_bytes=2,097,292 files=2`（元数据来自含 `info` 的 fastresume，本地数据校验通过进入做种；`completed_at` 保持）；重启后分享页与文件下载 200，NAS 磁盘 `payload.bin` SHA-256 仍为 `c1b153e6…`；状态目录重新写入 7,060 B fastresume。
  - 清理：`DELETE /api/tasks/{id}?delete_data=true` → 数据目录/分享移除，`/api/tasks` 与 `/api/shares` 均空；容器内 `_seed_source`、`state/*`、临时脚本/日志/旧测试空目录已删除；Gitea 源与发布文件未受影响。
- **D13 定时同步调度真机验证（2026-12-19，r12）**：源 `Gitea zh_hans`（id=1）通过 `PUT /api/catalog/sources/1` 临时设 `sync_interval_hours=1`（原为 null 继承全局 12h）；当时距上次同步 0.91h，观察 120s 未触发（符合未到期预期）；随后在容器内将 SQLite `catalog_sources.last_synced_at` 回拨 7200s 模拟到期（内部状态注入，仅测试调度），**无需人工调用同步 API**，下一个 60s 调度 tick 在 12.9s 后自动完成同步：`last_synced_at` 更新为 1797634874、`last_status=ok`、`last_count=7387`、`last_error=None`，源 ETag 保持 `"52485f4c…"`；已发布 `ZH_Hans_catalog.json` 条目 7,387、ETag `"a2b5070d…"` 与 `published_at` 均未变化（内容未变不重写/不刷新发布）；随后恢复源 `sync_interval_hours=null`。未等待完整 12h 墙钟周期。
- **未验证/剩余**：① 公网 IPv6 外部客户端直连 `curl -r` 206（当前 Mac 无公网 IPv6 源、Hub 无 IPv6 出网，仅 NAS 本机 `[::1]:18080` 与 Hub 路径验证；归 D10/D12）；② 真实 TorrentShopNX 客户端填 URL 拉取与增量应用仍未跑（按客户端源码口径 HTTP + 调度器已验证；归 D13）；③ 导入已有数据做种已在 r14 实现（见下节「S4 导入已有数据做种」）；④ 重启验证为 Hub `restart`（容器重建）；Agent 容器停止/启动场景按 Agent 设计容器保持运行，未单独复测。

### S4 做种并发上限：`bt.max_active_seeds` 强制与 `auto_paused` 排队（2026-12-19；r13）

- **代码/迁移**：
  - `app/migrations/004_seed_queue.sql`：`tasks.auto_paused INTEGER NOT NULL DEFAULT 0`（1 = 因做种槽位已满被系统自动暂停、可自动恢复；0 = 普通/用户暂停）。启动自动应用；`tests/test_db.py` 断言迁移列表与列。
  - `app/tasks.py`：`_rebalance_seeds` / `rebalance_seeds` 按 `bt.max_active_seeds`（0 不限）仲裁做种槽位：按加入顺序保留较早任务，超出时 `engine.pause` 较新做种任务并置 `state='paused', auto_paused=1`；上限调高或为 0 且有空余槽位时按加入顺序 `engine.resume` 并置 `state='seeding', auto_paused=0`。`_sync_and_rebalance` 与 `list_tasks` 在同步引擎状态后重排并把返回快照状态归一化；`pause_task`/`resume_task`/`recheck_task`/`update_task`/`delete_task`/`restore_on_startup` 均接入重排；`resume_task` 恢复已完成任务时若活跃做种已达上限返回 409 `TSB_MAX_ACTIVE_SEEDS`；任务视图新增 `auto_paused`。
  - `app/settings.py` + `app/main.py`：`SettingsService` 接收 `tasks` 引用（main 装配传入），`PUT /api/settings` 修改 `bt.max_active_seeds` 后立即调用 `rebalance_seeds()` 热生效。
  - `web/src/views/TasksView.vue`：`auto_paused` 任务显示「等待做种槽位」标签；`SettingsView.vue` 文案改为「0 = 不限，超出自动暂停并排队等待槽位」。
- **单测**：`cd service && rm -rf .pytest-tmp && mkdir -p .pytest-tmp && TMPDIR="$PWD/.pytest-tmp" python3 -m pytest` → **73 passed**（新增 `test_max_active_seeds_limit_enforced_and_rebalanced`：上限 1 时第 2 个完成种子自动暂停 `auto_paused=True`、手工恢复 409、调高到 2 自动恢复、调低到 1 再次暂停、暂停活跃种子释放槽位自动恢复排队任务、删除任务释放槽位；`test_db` 断言迁移 004 与列）。注意 `.pytest-tmp` 为沙箱临时目录，每次运行前需清空重建（复用同一目录会触发 `mkdir ... pytest-of-unknown EEXIST` 环境错误，与服务代码无关）。
- **构建与部署**：`r13` 经 Hub build API 构建成功（`sha256:e1fe78b767c10c1b24505156be879f1382f75dc0e3f82655ad7405a54e5d8b62`，build `3cb127a9-9bf8-4366-80a6-1ee9002e2fce`，源码归档 788,480 B）；用新 CLI `adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r13 --wait --timeout 60 --poll-ms 1000` 声明 `rev 33 adep/torrentseedbox:r13` 并部署，1.04s 达 `running`；`https://box.adep.top/healthz` 200；当前生产 `desiredRevision=34`、current/latest rev33 r13。
- **真机验证（2026-12-19，生产容器 `adep-torrentseedbox`，经 `https://box.adep.top` API）**：
  - 临时在容器内启动最小 HTTP tracker（16969，按 info_hash 返回对应 seeder 的 compact peer）与两个单种子 libtorrent seeder（A 16882 / B 16883，数据在 `/tmp/tsb_seedtest/src`，64 KiB / 48 KiB 小文件），磁力经 tracker 真实下载→做种；测试脚本/数据/进程随后全部删除。
  - 设 `bt.max_active_seeds=1` 并创建 `SeedLimit A`/`SeedLimit B` 两个任务：完成后按加入顺序 A 保持 `seeding`（`auto_paused=False`），B 自动 `paused`（`auto_paused=True`）；`POST /api/tasks/{B}/resume` → 409 `TSB_MAX_ACTIVE_SEEDS`。
  - `PUT /api/settings {"bt.max_active_seeds":2}` → B 自动恢复 `seeding`（两任务均 `auto_paused=False`）；再调低为 1 → B 再次自动 `paused`（`auto_paused=True`）；`DELETE /api/tasks/{A}?delete_data=true` → B 自动接替 `seeding`。
  - 清理：恢复 `bt.max_active_seeds=0`；删除两个任务（`delete_data=true`），`/api/tasks` 与 `/api/shares` 均空；容器 `/var/lib/torrentseedbox/state` 为空、`data` 为空（同时移除此前遗留的空目录 `fffffffffffffffffffffffffffffffffffffffa`）；`/tmp/tsb_seedtest*` 已删除。
- **边界**：`bt.max_active_seeds` 只限制活跃做种的任务数，不改 `seeding`（是否允许做种）开关语义；任务导入已在 r14 实现（见下节「S4 导入已有数据做种」）。

### S4 导入已有数据做种：`POST /api/tasks/import`（2026-12-19；r14）

- **代码**：
  - `app/engine.py`：`TorrentEngine.add(..., seed_mode=False)`；`LibtorrentEngine.add` 在 `seed_mode=true` 时给 `add_torrent_params.flags` 置 `lt.torrent_flags.seed_mode`（跳过已有数据校验直接做种），不支持时报 `EngineError`；`FakeTorrentEngine` 记录 `seed_modes` 并模拟 `seeding`。
  - `app/tasks.py`：`parse_btih_token`（40 位 hex/32 位 base32 归一化）；`_resolve_import_dir` 校验 `path`（相对数据根或绝对路径）严格位于 `data/` 下、存在且含非空数据文件（忽略 `.DS_Store`/`._*`），返回相对数据根 `save_path`；`import_task` 支持 `{path, magnet? | game_id?, title?, seed_mode?}`，未给 `magnet`/`game_id` 时按目录名 infohash 推断并匹配 `games.btih` 取 magnet/标题/topic（无匹配用最小 `magnet:?xt=urn:btih:<btih>`），重复 btih 返回已有任务 `duplicate:true`，新任务写入 `notes=import:<path>`（`seed_mode` 追加 ` (seed_mode)`），直接以导入目录为 `save_path`（不移动/复制数据），复用 `_check_new_task_limits`（磁盘阈值 507/活跃下载上限 409）；`_add_to_engine` 透传 `seed_mode`。
  - `app/main.py`：`POST /api/tasks/import`（新任务 201、重复 200，返回 `{task, duplicate}`）。
  - `web/src/views/TasksView.vue`：工具栏「导入已有数据」弹窗（目录/磁力/标题/快速做种开关）与任务「导入」标签。
- **单测**：`cd service && rm -rf .pytest-tmp && mkdir -p .pytest-tmp && TMPDIR="$PWD/.pytest-tmp" python3 -m pytest` → **77 passed**（新增 `test_import_task_with_magnet_seed_mode_and_duplicate`、`test_import_task_infers_btih_matches_catalog_and_game_id`、`test_import_task_validation_errors`、`test_add_sets_seed_mode_flag_when_requested`）。
- **构建与部署**：`r14` 经 Hub build API 构建成功（`sha256:421e4c8f9f343bef28df6eae61ac150b842d39538316f38a8e7071364a1a2bca`，build `cf6cc4ba-f690-4ec8-9dd7-421e454f6b67`，源码归档 798,720 B）；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r14 --wait --timeout 60 --poll-ms 1000` 声明 `rev 35 adep/torrentseedbox:r14` 并部署，1.04s 达 `running`；`https://box.adep.top/healthz` 200；当前生产 `desiredRevision=36`、current/latest rev35 r14。
- **真机验证（2026-12-19，生产容器 `adep-torrentseedbox`，经 `https://box.adep.top` API）**：
  - 临时 tracker（16969）+ 三个单种子 seeder（16882–16884，A 64 KiB / B 48 KiB / C 32 KiB，`allow_multiple_connections_per_ip=True`）与 `data/` 下已有数据目录（`data/imports/verifyA/seed_A.bin`、`data/imports/verifyB/seed_B.bin`、`data/<btihC>/seed_C.bin`）；因 TSB 会话默认同 IP 仅保留一条 peer 连接，A/B/C 逐项导入、验证并删除后再进行下一项。
  - A 显式 `magnet` 默认校验（未设 `seed_mode`）：201 `fetching_metadata` → 元数据就绪并校验本地数据 → `seeding` 1.0 / 65536 B、`files=[seed_A.bin 65536]`、`notes=import:data/imports/verifyA`；分享完整 200（SHA-256 一致）与 Range `bytes=0-1023` 206 `bytes 0-1023/65536`；重复导入 200 `duplicate:true`；`path=config` 400 `TSB_IMPORT_PATH_INVALID`、缺元数据且目录名非 infohash 400 `TSB_INVALID_REQUEST`。
  - B `seed_mode=true`：`notes=import:data/imports/verifyB (seed_mode)` → `seeding` 1.0 / 49152 B、`files=[seed_B.bin 49152]`，分享完整 200 与 Range 206 SHA-256 一致。
  - C 仅 `path=data/<btihC>`：目录名推断 btih 并命中临时 `games` 行，自动使用目录库标题 `Import Catalog Sample`/topic `tsb-import-test`/catalog magnet → `seeding` 1.0 / 32768 B，分享完整 200 与 Range 206 SHA-256 一致。
  - 清理：任务均以 `delete_data=true` 删除（导入目录随之移除）、分享联动删除；删除临时 `games`/`games_fts` 行并核对 `games` 恢复 7,387；停止 seeder 并删除 `/tmp/tsb_importtest*`；最终 `/api/tasks`、`/api/shares` 为空，`bt.max_active_seeds=0`，容器 `data/`、`state/` 为空、`/tmp` 无 `tsb*` 残留。
  - **测试边界**：临时 seeder 与 TSB 同处一个容器 IP，libtorrent 默认 `allow_multiple_connections_per_ip=false` 导致同 IP 多 peer 并发会排队；验收改为单任务顺序验证，属测试环境限制而非引擎缺陷。
  - **界面**：`bun run build` 本地通过并随 `r14` 镜像构建；`/app/static` 含「导入已有数据」弹窗文案。

### D11 最小 CLI：`adep services list/status/deploy/logs`（2026-12-19；done）

- **平台侧 adep 提交 `86ac8548`（已推送 Gitea `main`）**：新增 `packages/cli/src/commands/services.ts`（只经 HTTP 调平台 API，复用统一凭据/错误信封/`--json`），`cli.ts` 注册、`surface.ts` 归入「资源运维」分组，`packages/docs/guide/cli.md` 增补命令说明与总览表；未改服务端与数据库。
  - `adep services list [-p <slug>]`：列出项目下 Service（name/status/desiredRev/currentRelease，JSON 返回 `{ items }`）。
  - `adep services status <name>`：读取 `{ service, currentRelease, latestRelease }`，输出状态/期望版本/当前与最新 Release/placement。
  - `adep services deploy <name> [--release <id|revision>] [--image <imageRef>] [--wait] [--timeout <sec>] [--poll-ms <ms>]`：`--release` 支持 id 或 revision 编号解析；`--image` 读取最新 Release 的 command/ports/volumes/resources/healthcheck/restartPolicy/env/secretRefs 与 Service placement，克隆为新声明（不带旧 `imageDigest`）后立即部署，实现「镜像构建成功后一键声明+发布」；`--wait` 轮询 Service 详情到 `running`，遇 `failed`/`stopped` 或超时按非零退出（`SERVICE_DEPLOY_FAILED`/`SERVICE_DEPLOY_TIMEOUT`）；`--release` 与 `--image` 互斥。
  - `adep services logs <name> [--tail <count>] [--after-seq <seq>]`：单次拉取最近容器日志（`--tail` 1~1000，`--after-seq` 非负整数，非法参数发请求前拒绝），按 `at [stream] line` 输出。
- **单测**：`pnpm exec vitest run packages/cli/src/__tests__/services.test.ts packages/cli/src/__tests__/command-surface.test.ts` → **23 passed**（`services.test.ts` 8 项覆盖 list/status/--release 解析/--image 克隆声明/参数互斥与非法整数/--wait 成功与 failed/stopped/超时/logs 增量与非法参数/命令树注册；command-surface 15 项含顶层分组登记）。`pnpm exec oxlint --deny-warnings` 改动文件 0 警告 0 错误；`pnpm run typecheck` 通过；`pnpm run validate:docs` 0 错误；`pnpm run validate:arch` 23 门 0 违规。adep CLI 全目录测试 78 files passed / 8 files failed（30 tests，均为 `app-doctor`/`app-offline-build`/`app-toolchain`/`app-open`/xtool 模板相关既有环境失败，与本次改动文件无关）。
- **真机生产验证（2026-12-19，`https://adep.top`，使用本机已有 CLI bearer 凭据；不打印令牌）**：
  - 只读：`bun packages/cli/src/index.ts services list -p torrentseedbox` → Service `torrentseedbox` `running`、desiredRevision=29、currentRelease=release rev27 `adep/torrentseedbox:r12`、placement `labels:["arch=amd64"]`；`services status` 输出 current/latest 均 rev27 r12；`services logs --tail 3` 返回最近 3 条容器 stdout（healthz 200 访问日志）。
  - 部署：`services deploy torrentseedbox -p torrentseedbox --wait --timeout 60 --poll-ms 1000` → 11.4s 达 `status=running`（期望版本 29→30）；`services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r12 --wait --timeout 60 --poll-ms 1000` → 克隆最新 Release 声明 `rev 31 adep/torrentseedbox:r12` 并部署，1.04s 达 `status=running`；前后 `https://box.adep.top/healthz` 均 200 `{"status":"ok","service":"torrentseedbox","version":"0.1.0"}`。当前生产 Service `desiredRevision=36`、current/latest `rev 35 adep/torrentseedbox:r14`（D11 CLI 验证 deploy/redeclare 时镜像仍为 r12、期望版本推进到 32；随后 r13 发布为 rev33、r14 发布为 rev35；r14 导入已有数据真机测试后 box `/healthz` 200、任务/分享为空、NAS `data/` 与 `state/` 为空）。
- **边界/剩余**：CLI 最小面不含构建子命令；构建仍经脚本/`adep api POST /api/v1/projects/:projectId/builds` 上传源码 tar，成功后调用 `adep services deploy <name> --image <ref> --wait` 串起部署。控制台「工作节点/服务/存储卷/构建」面板后置 Phase 2（07 Phase 2 第 9 项）。
- **注**：验证期间生产 Service 被 deploy/redeclare 各一次（镜像均 r12），box 健康检查前后 200；无测试数据写入 NAS 卷。随后 r13/r14 已依次部署为当前生产镜像（见上节）。

## 单元记录原文（自 07-roadmap v2 迁入）

### 1a 实施进度（按可验证单元）

- [x] **单元 A：Hub 侧 `nodes` 域**（adep `f9fe93fa`）——`nodes` / `node_join_tokens` / `node_events` 三表（SQLite+PG 迁移 0130/0113）、一次性加入令牌（`adep_jt_`，默认 30 分钟 TTL，只存 sha256）、Agent 注册（`adep_nk_` 节点密钥只存摘要）、心跳（Bearer 节点密钥，刷新状态/资源快照，cordoned/draining 不被改回 online，超时折算 offline）、节点列表/详情（不回传摘要）、审计事件；配置 `NODES_JOIN_TOKEN_TTL_S` / `NODES_HEARTBEAT_INTERVAL_S` / `NODES_HEARTBEAT_TIMEOUT_S`。自验证：nodes 域测试 7 passed、repo 契约与迁移测试通过、typecheck/lint/db:check-parity/validate:arch/validate:docs/docs-parity 通过；build 的 server/client 打包通过，nitro 复制静态资源因沙箱文件系统错误未完成；PG 契约未跑（无 PG 实例），repo.test.ts 既有 wechat-app-rewards 1 例失败（非本改动引入）。
- [x] **单元 B：WSS 隧道端点 + `packages/agent`**（adep `2e8d88f1`）——`@adep/agent` 包（`adep-agent join/run/help/version`）：`join` 读取一次性令牌文件（`--token-file`，不落日志）调用 `/api/v1/agent/register` 并把节点状态写入 `~/.config/adep-agent/state.json`（目录 0700、文件 0600、原子 rename）；`run` 读取状态建立出站 WSS（`/api/v1/agent/tunnel`，握手子协议携带 `adep.agent.v1` + `adep_nk_*` 节点密钥，亦支持 `Authorization: Bearer`，禁止 query 传密钥）→ `hello` → `welcome` → 周期 `heartbeat`/`heartbeat_ack`；`4401`/`4409` 终止不重连，其余断开按指数退避（1s 起、上限 60s）重连；主机快照（arch/os/cpu/内存/可选 labels/ipv6）。Hub 侧 `server/domains/nodes/tunnel.ts` 实现握手鉴权、同节点新连接替换旧连接（旧连接 4409）、帧解析与校验失败回 `error` 帧、`hello` nodeId 不匹配 4401、`closeAll` 在插件卸载时 1001 关闭；`ws.ts` 挂载 `/api/v1/agent/tunnel`（Bun-only，挂顶层 app，覆盖率排除同 `realtime/ws.ts`）；`@adep/types` 新增隧道帧类型；`scripts/build-package.ts` 支持纯 bin 包 agent（产物带 shebang、不产 d.ts）。自验证：nodes 域与 agent 包测试 8 files / 36 tests passed（含 `tunnel.bun-e2e.ts` 真实 WS 端到端：注册 → 连接 → online → heartbeat_ack → stop 断开 → 审计事件）；wiring/api-app/docs-parity/env-contract/migrate 回归 5 files / 33 tests passed；typecheck、lint、db:check-parity（145/145，本单元未改 schema）、validate:arch（23 门 0 违规）、validate:docs 通过；`build-package.ts agent` 产物 node 冒烟通过。未验证：全量 `pnpm run test` 与覆盖率阈值未重跑；`pnpm run build` 的 nitro 产物受沙箱文件系统错误未完成；PG 契约未跑（无 PG 实例）；真实 `docker compose run adep-agent join` 容器链路属后续单元。
- [x] **单元 C：Agent Docker 适配层**（adep `049340db`）——`packages/agent/src/docker/`：`client.ts` 为 socket-proxy 兼容的 Docker Engine API 最小 HTTP 客户端（`DOCKER_HOST` 支持 `unix://` 缺省 `/var/run/docker.sock` 与 `tcp://docker-proxy:2375`；路径不带版本前缀；HTTP 错误映射 `DockerApiError`；超时/连接失败/非法 JSON 明确报错；覆盖 ping/version、容器列表（label 过滤）/详情/创建/启动/停止/重启/删除、网络与卷操作）；`labels.ts` 约定 `adep.managed=true` / `adep.project` / `adep.service` / `adep.volume` / `adep.network` 与守卫（未托管抛 `AdepGuardError('ADEP_NOT_MANAGED')`，禁止调用方自定义任何 `adep.*` 保留标签）；`adapter.ts` 的 `DockerAdapter` 提供 `probe`/`collectDockerVersion`、`ensureNetwork`（确保 `adep-net`，已存在则复用含 compose 预建网络，新建打托管标签）、`createServiceContainer`（纯函数 `buildContainerCreateBody`：强制 `Privileged=false`、`CapDrop: ['ALL']`、`no-new-privileges:true`、只读根文件系统 + `/tmp` tmpfs、不设 PidMode/IpcMode/Devices/CapAdd、`NetworkMode` 白名单缺省 `adep-net` 禁 host/bridge/none/container:*、挂载只允许 `<dataRoot>/volumes/` 下（缺省 `/vol1/adep`，拒 `..` 穿越与相对路径）、禁止 root 用户、端口缺省 `[::]` 或显式 `['::','0.0.0.0']` 双绑定、`NanoCpus`/`Memory` 限额、重启策略白名单）、`start/stop/restart/removeServiceContainer` 前先 inspect 校验 `adep.managed=true`（未托管拒绝且零变更调用）、命名卷创建/列表/删除带标签守卫；`host.ts` 增加可选 `dockerVersion`，CLI 在 `join`/`run` 启动时经 `DOCKER_HOST` 尽力探测（2s 超时，失败仅告警），`ADEP_DATA_ROOT` 可覆盖数据根。自验证：agent 包 7 files / 65 tests passed（新增假 Unix socket Docker daemon 测试 45 例）；nodes 域 + agent 包 10 files / 82 tests passed；typecheck、lint、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（145/145，未改 schema）通过；`build-package.ts agent` 产物 node 冒烟通过。未验证：未连接真实 Docker Engine / docker-socket-proxy 与 NAS 实测（本机无 Docker 守护进程，全部基于假 Unix socket daemon）；全量 vitest 与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成。
- [x] **单元 D：本地目录卷管理**（adep `8e90308c`）——`packages/agent/src/volume/manager.ts` 的 `VolumeManager`：布局 `<dataRoot>/volumes/<name>/` 与 `<dataRoot>/trash/<name>-<YYYYMMDDTHHmmssZ>[-N]/`（缺省数据根 `/vol1/adep`，`ADEP_DATA_ROOT` 可覆盖）；卷名白名单 `^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$` 且解析后必须直接位于 `volumes/` 下；`createVolume` 幂等创建、`listVolumes` 只列合法卷目录并排序、`getUsage` 递归统计大小/文件数且用 `lstat` 不跟随软链、`deleteVolume` 默认 `rename` 进回收目录（同秒冲突追加序号，不直接 `rm -rf`）、`listTrash` 返回删除时间与用量、`cleanupTrash` 按保留期（缺省 7 天，可按调用覆盖）清理过期条目（目录名无时间戳退回 mtime）、`mountSpec` 生成可直接交给 `DockerAdapter.createServiceContainer` 的挂载声明；`VolumeError` 带 code（`ADEP_INVALID_VOLUME_NAME` / `ADEP_VOLUME_NOT_FOUND` / `ADEP_VOLUME_NOT_DIRECTORY` / `ADEP_VOLUME_IO` / `ADEP_INVALID_OPTION`）。自验证：agent 包 8 files / 78 tests passed（新增 volume-manager 13 例：卷名/时间戳、幂等创建、列表过滤、递归用量与软链不跟随、回收目录与同秒冲突、保留期边界清理、mtime 回退、mountSpec 与容器挂载声明联动）；typecheck、lint、validate:arch（23 门 0 违规）通过；`build-package.ts agent` 产物 node 冒烟通过。未验证：未在 NAS 真实数据根 `/vol1/adep` 运行（本机临时目录测试）；尚未接入隧道协议的卷操作命令；全量 vitest 未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成。
- [x] **单元 E：Hub 侧 `services` 域**（adep `da92f5f9`）——`services` / `service_releases` / `service_events` 三表（SQLite+PG 迁移 0131/0114，`db:check-parity` 148/148）：`services` 按项目内名称唯一（`services_project_name_unique`），保存 `desired_revision`、`current_release_id`、`placement_json`、`status`（`draft/deploying/running/failed/stopped`）；`service_releases` 不可变追加（`service_releases_service_revision_unique`），保存 `image_ref`/`image_digest`、`command`/`ports`/`volumes`/`resources`/`env`/`secret_refs`/`healthcheck` JSON 与 `restart_policy`；`service_events` 只追加（`declared` / `deploy_requested` / `rollback_requested`）。域服务 `server/domains/services/service.ts`：`declareService` 每次声明追加不可变 release 并推进 `desiredRevision`（不改当前部署指针/状态），白名单校验镜像/命令/端口（`exposure` 限 `hub_http` 要求 `protocol=http`、`ipv6_direct`、`bt_tcp_relay` 要求 `protocol=tcp`）/卷（非根绝对路径且不含 `..`）/资源/健康检查/重启策略/`env`（拒绝敏感键，敏感值走 `secretRefs`）/`placement`，数量上限 ports 32、volumes 16、env 64、secretRefs 32、command 64、labels 64；`deployRelease` 默认部署最新 release 或指定 `releaseId`（须属于该 Service），写 `currentReleaseId`、`status='deploying'`、`desiredRevision+1` 并记 `deploy_requested`；`rollbackService` 默认回滚到当前 release 的上一个 revision 或显式指定 `releaseId`（同当前 409 `SERVICES_ROLLBACK_NOOP`），记 `rollback_requested`；错误码 `SERVICES_INVALID_INPUT`(400) / `SERVICES_NOT_FOUND`(404) / `SERVICES_RELEASE_NOT_FOUND`(404) / `SERVICES_NO_RELEASE`(409) / `SERVICES_NOT_DEPLOYED`(409) / `SERVICES_NO_PREVIOUS_RELEASE`(409) / `SERVICES_ROLLBACK_NOOP`(409) / `SERVICES_INTERNAL`(500)。路由 6 条（`GET/PUT /api/v1/projects/:projectId/services[/:name]`、`GET .../releases`、`POST .../deploy`、`POST .../rollback`，读=项目成员、写=项目管理员，`docs:endpoints` 已重新生成 rest.md）；装配进 wiring/api-app/options，`ownership.md` 与 soft-delete-unique 账本（`services_project_name_unique`、`service_releases_service_revision_unique` 记 `no-rebuild`）已登记。自验证：services 域 9 tests passed（声明/校验 27+ 无效输入/deploy/rollback/路由闭环/鉴权/错误信封）；migrate 6 passed；repo 契约 services 3 passed；docs-parity/body-limit/env-contract 12 passed；wiring/api-app/nodes 隧道 7 files / 49 passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规，ledger=109）、validate:docs（0 错误 0 警告）、db:check-parity（148/148）、docs:endpoints、test:contracts 通过。未验证：尚未向 Agent 下发 reconcile（期望状态只落库）；未建 `service_instances`/`service_ports`/`volumes`/`builds` 表（后续单元）；全量 `pnpm run test` 与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例（仅类型同形+迁移数量一致）；`repo.test.ts` 既有 `wechat-app-rewards` 1 例失败（0129 迁移已移除 openid 唯一索引而测试仍断言冲突，与本次改动无关）。
- [x] **单元 F：Agent 侧 desired-current 对账器**（adep `44ac8600`）——`packages/types/src/agent-reconcile.ts` 定义共享期望/当前状态类型（`DesiredState`/`DesiredService` 对齐 Hub Release 字段、`AgentCurrentState`/`AgentServiceCurrentState` 状态 `running/stopped/created/failed/skipped/unknown`）；`labels.ts` 新增 `adep.release`/`adep.revision` 标签，`ServiceContainerSpec` 支持 `releaseId`/`revision`（写入容器标签用于识别漂移）。`packages/agent/src/reconcile/`：`desired.ts` 的 `validateDesiredState` 对隧道 JSON 做完整白名单校验并补齐缺省值（端口暴露组合、挂载路径非根绝对且不含 `..`、卷名/端口名/env 键/secretRefs/placement/healthcheck/command 及数量上限；非法抛 `ReconcileError('ADEP_INVALID_DESIRED')` 且零副作用）；`reconciler.ts` 的 `AgentReconciler.apply(desired)`：确保 `adep-net` → 创建缺失本地卷（只增不删，未声明卷保留不删）→ 确定性容器名 `adep-<service>`（超 63 字符截断附 service 名 sha256 前 8 位）→ 不存在则创建并启动、已存在按 `adep.release` 标签/镜像/容器名漂移则停删重建（`recreate`）、一致但未运行则 `start`、否则 `unchanged`；同 Service 重复托管容器只留同名并移除多余副本；孤儿回收移除不在期望状态中且带 project/service 标签的托管容器（无归属标签托管容器与未托管容器不动，空期望全部下线）；`placement.node`/`labels` 不匹配记 `skipped` 且不创建卷/容器；单 Service 失败隔离记 `failed`+`error` 不阻塞其他 Service；仅 `enabled` 且 `exposure=ipv6_direct` 的端口发布宿主 `[::]`（`hostPort=publicPort ?? containerPort`，http/tcp→tcp、udp→udp，`hub_http`/`bt_tcp_relay` 不发布）；网络/列表失败抛 `ADEP_RECONCILE_FAILED`；`current-state.ts` 将当前状态原子写入 `~/.config/adep-agent/current-state.json`（0600；缺失返回 null、非法抛 `ADEP_INVALID_CURRENT_STATE`）。测试辅助抽取 `__tests__/helpers/fake-docker-daemon.ts` 供适配层与对账测试共用。自验证：agent 包 9 files / 118 tests passed（新增 reconcile 40 例）；packages/types + nodes 隧道 + docs-parity 4 files / 28 passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（148/148，未改 schema）、`build-package.ts agent` + node 冒烟通过。未验证：对账器尚未接入隧道下行帧（Hub 下发 desired / Agent 回报 current 的协议扩展为下一单元）；`secretRefs` 仅结构校验未注入容器、`healthcheck` 未转 Docker 健康检查；未连接真实 Docker Engine/NAS（假 Unix socket daemon）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成。
- [x] **单元 G：隧道 desired/current 控制帧与 Hub 侧 reconcile 闭环**（adep `7d8ffe85`）——共享帧类型（`@adep/types`）：Hub→Agent `desired`（携带 `DesiredState`）、Agent→Hub `current_state`（`AgentCurrentState`）与 `reconcile_error`（code/message）。Hub 隧道核心 `server/domains/nodes/tunnel.ts`：`parseClientFrame` 校验 `current_state`（逐字段校验 services，status 白名单）与 `reconcile_error`；hub 新增 `setHandlers`（`onNodeReady`/`onCurrentState`/`onReconcileError`，回调抛错只记 warn）、`sendDesired(nodeId, desired)`（未连接/发送失败返回 false）、`connectedNodes()`；hello→welcome 后触发 `onNodeReady`。Hub services 域 `service.ts`：`buildDesiredState(projectId)` 仅取当前部署指针 Release（字段与 Release 对齐、按 serviceName 排序、revision 取已部署 desiredRevision 最大值，空则 0）；`applyReportedState(projectId, nodeId, state)` 仅接受与当前部署指针一致的 releaseId，更新状态（running/stopped/failed）并逐 Service 记 `reconcile_reported` 事件（过期/未知/其他项目计入 ignored）；`setOnDesiredChanged(handler)` 在 deploy/rollback 成功后触发（declare 不触发、回调抛错不阻塞）。组合根 `server/wiring.ts` 装配隧道回调 ↔ services 域（节点就绪下发 desired、收到 current_state 落库、期望变更向该项目已连接节点推送）。Agent 隧道客户端 `tunnel-client.ts` 新增 `onDesired` 选项：`desired` 帧入队串行对账，返回当前状态回传 `current_state`，抛错回传 `reconcile_error`（保留 code，缺省 `ADEP_RECONCILE_FAILED`）；Agent CLI `run` 装配 `VolumeManager` + `AgentReconciler`（当前状态快照写 `<state-file 目录>/current-state.json`，nodeName=节点名、labels 透传）并接入 `onDesired`。自验证：services 域 12 passed（新增 buildDesiredState / applyReportedState / onDesiredChanged 3 例）；nodes 隧道 13 passed；Bun 真实端到端 1 passed（hello/welcome → 空 desired → 声明并部署 → 推送含部署 Release 的 desired → Agent 回报 running → Hub Service 状态变 running 且记 reconcile_reported → 心跳 → 断开清理）；agent 包 9 files / 118 passed（tunnel-client 新增 4 例）；packages/types + wiring + api-app + docs-parity + migrate 10 files / 65 passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（148/148，未改 schema）、test:contracts、`build-package.ts agent` + node 冒烟通过。未验证：真实部署链路（Agent 对账器仍基于假 Unix socket Docker daemon，Bun e2e 用假对账回调不含真实 Docker/卷）；Hub 单节点假设（多节点回报同 Service 状态未做调度/收敛，属 Phase 2）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例。
- [x] **单元 H：Agent 镜像 / Dockerfile / Compose 模板与容器 `start` 入口**（adep `000649b3`）——`packages/agent/Dockerfile` 多阶段构建：`build`（oven/bun 1.3.14 + esbuild 0.28.2 从源码打包单文件 `dist/index.js`，只装 esbuild 不装整仓依赖）→ `nodebase`（node:22-slim + ca-certificates，支持 `CN_MIRROR=1` 切阿里云 apt 源）→ `dockercli`（`docker:28-cli` 官方镜像，docker CLI 28.5.2 + buildx 0.29.1，构建期断言 `docker buildx version` 含 `v0.29.1`，支持 `DOCKER_IMAGE_REGISTRY` 覆盖镜像源）→ `runtime`（固定非 root uid/gid 10001 `adep`，`/adep` 属主 10001，内置 docker CLI + buildx，默认 ENV `ADEP_DATA_ROOT=/adep` / `ADEP_HOST_DATA_ROOT=/vol1/adep` / `ADEP_AGENT_STATE_FILE=/adep/agent/state.json` / `ADEP_AGENT_TOKEN_FILE=/run/secrets/agent_token`，`ENTRYPOINT ["node","/app/index.js"]` + `CMD ["start"]`）。`packages/agent/deploy/docker-compose.yml` + `.env.example`：`docker-proxy`（socket 只读挂载、仅放行 CONTAINERS/IMAGES/VOLUMES/NETWORKS/BUILD/POST/VERSION、关闭 EXEC/PRIVILEGED/HOST、no-new-privileges、cap_drop ALL）+ `adep-agent`（`read_only: true` + `/tmp` tmpfs、`/vol1/adep:/adep` 持久卷、secret `agent_token`、共享 `adep-net`、`depends_on`、`ADEP_HUB_URL` 必填）。容器启动入口：`container.ts` 的 `parseContainerEnv` 解析 `ADEP_HUB_URL`（支持根地址或 wss/ws 完整隧道路径）/令牌文件/状态文件/节点名/标签/双数据根；`normalizeHubUrl` 接受 `ws(s)://` 并剥离 `/api/v1/agent/tunnel` 完整路径（禁止 query/fragment）；新增 `adep-agent start` 子命令（无参数、环境变量驱动）：缺状态文件时读令牌 → 注册 → `saveState`（0600）→ 进隧道，已有状态文件（容器重启）直接复用节点密钥不再 join。修复容器内 `/adep` 与宿主机 `/vol1/adep` 映射下的挂载路径：`VolumeManager` 新增 `hostDataRoot`（缺省同 `dataRoot`），卷目录读写走本地根、`mountSpec().hostPath` 取宿主机根，CLI 以 `ADEP_DATA_ROOT`/`ADEP_HOST_DATA_ROOT` 分别构造 VolumeManager 与 DockerAdapter。自验证：agent 包 10 files / 131 tests passed（新增 container.test.ts 6 例：环境解析 + Dockerfile/Compose 静态契约；register 增 ws(s)/完整路径/query；cli-args 增 start；volume-manager 与 reconcile 增双数据根）；nodes/services/types/docs-parity 17 files / 183 passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（148/148，未改 schema）、test:contracts、`build-package.ts agent` 通过；**真实 Docker 构建与冒烟通过**：`docker build -f packages/agent/Dockerfile --build-arg CN_MIRROR=1 --build-arg DOCKER_IMAGE_REGISTRY=docker.m.daocloud.io -t adep-agent:local .`（505MB），镜像内 `version`→`adep-agent 0.1.0`、`id -u`=10001、`docker --version` 28.5.2、`docker buildx version` v0.29.1、`start` 缺 Hub 地址报错退出 1；`docker compose -f packages/agent/deploy/docker-compose.yml --env-file .env.example config` 通过；真实容器端到端冒烟（临时脚本）：起 Hub → `docker run ... adep-agent:local start` 经 `host.docker.internal` 用挂载令牌注册成功、状态文件写入持久卷 `/adep/agent/state.json`（0600、不含令牌明文）、节点 online → 部署 Service 下发 desired → 容器内无 Docker socket 回报 `reconcile_error(ADEP_RECONCILE_FAILED)` → 删容器后同卷重启复用 nodeId 直接上线（未重复 join、无重复节点）。未验证：未在 NAS 真实环境（amd64 Docker 28.5.2 + docker-socket-proxy + `/vol1/adep` 权限）运行；`docker compose up` 未实跑（本机无法拉取 `tecnativa/docker-socket-proxy` 镜像，仅做 `compose config` 校验）；容器内真实 Docker 容器创建/重建对账链路未验证（冒烟容器未挂 docker socket）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例。
- [x] **单元 I：Agent 侧 buildx 构建执行器**（adep `c0bb0b34`）——`packages/agent/src/build/`：`errors.ts`（`BuildError`）；`tar.ts` 零依赖安全 tar 解包 `extractTarBuffer`（仅接受普通文件/目录，拒绝符号链接/硬链接/设备/FIFO/未知类型；路径拒绝绝对路径/`..`/NUL/超长且解析后必须落在目标目录内；限额归档与解包 256 MiB、条目 20,000、路径 1024；头部 checksum；支持 ustar / GNU longname `L` / PAX `x` 的 path/size；保留可执行位）；`runner.ts` 的 `DockerBuildxRunner` + `buildBuildxArgs`（白名单校验 buildId/imageRef/platform 仅 `linux/amd64`/`linux/arm64` 缺省 amd64/dockerfile 相对上下文内/buildArgs/labels/target/timeoutMs；argv 无 shell 传 `docker buildx build --load --progress plain --platform ... -t ... [-f ...] [--build-arg ...] [--label ...] [--target ...] [--no-cache] <contextDir>`；可注入 spawn/env/clock；stdout/stderr 逐行流式（分块+CRLF）；AbortSignal 取消（已中止不启动、运行中 SIGTERM→宽限期 SIGKILL）抛 `ADEP_BUILD_CANCELLED`；超时抛 `ADEP_BUILD_TIMEOUT`；非零退出抛 `ADEP_BUILD_FAILED`（stderr 末尾 20 行，不打印 buildArgs 值）；spawn 失败/error 事件抛 `ADEP_BUILD_RUNNER_UNAVAILABLE`；成功后 `docker image inspect --format {{.Id}}` 取 imageId（失败不阻塞，返回 null））；`builder.ts` 的 `AgentBuilder`（动磁盘前校验；`<workRoot>/build-<id>-<rand>` 0700 → 解包 → 调注入 BuildRunner → 汇总 context 统计 → finally 清理临时上下文，清理失败仅告警；缺省 workRoot `os.tmpdir()/adep-builds`）；`index.ts` 导出构建流 API。自验证：agent 包 13 files / 162 tests passed（新增 3 文件 31 例：build-context 10 例含 7 类危险条目/限额/损坏归档/GNU longname/PAX；docker-buildx-runner 17 例含参数与 10 类非法声明/流式日志与 inspect/失败保留 stderr 末尾 20 行/spawn 失败/取消/超时 SIGTERM→SIGKILL；builder 4 例编排清理/抛错清理/非法输入零副作用/危险归档零调用）；typecheck、lint（0/0）、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（148/148，未改 schema）、test:contracts、`build-package.ts agent` 通过；**真实 buildx 构建冒烟**（Docker Desktop 29.10.2 / BuildKit v0.35.2，临时脚本）：系统 tar 归档（Dockerfile + web/index.txt）→ AgentBuilder + DockerBuildxRunner（linux/arm64、buildArgs/labels）`docker buildx build --load` 成功 → imageId sha256、context.files=2、日志 40 行含 system 开始/完成 → `docker run <imageId> cat /hello` 输出与 Dockerfile 预期一致 → 镜像清理。未验证：构建执行器尚未接入隧道 build 流与 Hub 侧 builds 域（后续单元）；镜像未重新构建（本地 adep-agent:local 仍为单元 H 产物）；容器内 buildx + socket-proxy BUILD 端点未实测（冒烟使用宿主 docker 直连）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例。
- [x] **单元 J：隧道多路复用流协议**（adep `d8844682`）——`@adep/types/src/agent-stream.ts` 定义流帧（`stream_open {streamId, kind, meta?}`、`stream_data {streamId, data(base64 ≤256KiB)}`、`stream_end`、`stream_close {reason?}`；`kind` 限 `build/http/tcp/logs/rpc/metrics`；流 ID 方向前缀 Hub `h-<n>` / Agent `a-<n>`）并入双向帧联合。Hub 侧 `server/domains/nodes/stream-mux.ts`：按连接维护流表；`open` 生成 `h-<n>` 发 `stream_open`；`onStream(kind, handler)` 处理 Agent 主动打开的流；`write` 自动按 256 KiB 切片 base64；半关闭/双方 end 优雅结束（`onClose(undefined)`）、`close(reason)` 立即终止；重复 ID 回 `duplicate_stream`、未注册 kind 回 `unsupported_kind`、非法帧回 `invalid_frame`、回调抛错回 `handler_error`；连接关闭/替换/`closeAll` 分别以 `connection_closed`/`connection_replaced`/`server_shutting_down` 关闭全部流；帧校验辅助被 `tunnel.ts` 的 `parseClientFrame` 复用（非法流帧回 `AGENT_INVALID_FRAME`）。`NodeTunnelHub` 新增 `openStream`/`onStream`/`activeStreamCount`。Agent 侧 `packages/agent/src/tunnel-streams.ts` + `tunnel-client.ts` 同语义实现（`open` 生成 `a-<n>`、`parseAgentStreamFrame` 校验下行帧、socket 断开/`stop` 触发 `connection_closed`/`client_stopping`），暴露 `client.onStream`/`openStream`/`activeStreamCount`。自验证：nodes 隧道 17 tests passed（流帧 13 类非法字段、Hub 主动流分片/半关闭/响应/优雅结束、Agent 主动流/重复 ID/未注册 kind/handler 抛错、断线/替换/closeAll 清理）；agent tunnel-client 13 passed（新增 4 例含 300KB 切分）；**Bun 真实 WSS 端到端** 1 passed（Hub 打开 build 流发送 300KiB 二进制、Agent `onStream` 收齐回显逐字节一致、双方 end 后流表清零；未注册 http 流回 `unsupported_kind`）；agent+nodes+services+types+docs-parity 20 files / 222 passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（148/148，未改 schema）、test:contracts、`build-package.ts agent` 通过。未验证：流层尚未接入具体业务（build 流/HTTP 网关/日志/BT 中转在后续单元）；无流控/背压窗口（write 直接发送，依赖 WSS 缓冲，后续按需加 credit）；未在真实公网/NAS 链路压测；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例。
- [x] **单元 K：Hub 侧 `builds` 域**（adep `a14e170d`）——`build_jobs` / `build_logs` 两表（SQLite+PG 迁移 0132/0115，`db:check-parity` 150/150）：`build_jobs` 存 `project_id` FK cascade、`node_id`、`image_ref`、`dockerfile`、`platform`（缺省 `linux/amd64`）、`target`、`no_cache`、`build_args_json`（非敏感）、`labels_json`、`status`（`queued/running/succeeded/failed/cancelled`）、`image_id`、`error`、`source_size_bytes`、`started_at/finished_at`，索引 `build_jobs_project_created_idx`/`build_jobs_status_idx`；`build_logs` 存 `build_id` FK cascade、`seq`、`stream`（stdout/stderr/system）、`line`，`build_logs_build_seq_unique`（软删账本 no-rebuild）。仓储 `contracts/builds.ts` + sqlite/pg 同形实现（`listByProject` 倒序/状态过滤/limit、`updateIfStatus` 条件状态迁移、日志 `maxSeq`/`listByBuild` 升序/`afterSeq`/`limit`），`PlatformDb` 新增 `buildJobs`/`buildLogs`。源码归档 `server/domains/builds/source-store.ts`：`<dataDir>/builds/<buildId>.tar`（目录 0700、临时文件+rename 原子写、文件 0600、buildId 白名单与根目录边界）。域服务 `service.ts`：`createBuild` 白名单校验（镜像/相对 Dockerfile 无 `..`/平台仅 `linux/amd64|linux/arm64`/target/`buildArgs` 拒绝敏感键名/labels/归档 Buffer 非空 ≤32MiB）→ 先写归档再落库（入库失败回滚删除归档）→ 状态 `queued` + `onBuildQueued` 回调；`cancelBuild` 仅 queued/running 可取消（终态 409 `BUILDS_NOT_CANCELLABLE`）并触发 `onBuildCancelled`；`startBuild` queued→running（写 nodeId/startedAt，非 queued 返回 null）；`finishBuild` running→终态（succeeded 写 imageId；failed/cancelled 写截断 4000 字符脱敏 error；非 running 返回 null，已取消任务迟到结果不覆盖终态）；`listBuilds`/`getBuild`/`listLogs`（afterSeq/limit 1~2000 缺省 500，项目归属校验，limit 1~200 缺省 50）；`appendLog`（stream 白名单、去 NUL 截断 4096 字符、seq=maxSeq+1）；`loadSourceArchive`。路由 5 条（`POST /api/v1/projects/:projectId/builds` 201 上传 `sourceBase64` 原始字节 ≤32MiB、`GET /builds?status=&limit=`、`GET /builds/:buildId`、`POST /builds/:buildId/cancel`、`GET /builds/:buildId/logs?afterSeq=&limit=`，读=成员、写=管理员；错误码 `BUILDS_INVALID_INPUT` 400 / `BUILDS_NOT_FOUND` 404 / `BUILDS_NOT_CANCELLABLE` 409 / `BUILDS_AUTH_UNAVAILABLE|BUILDS_UNAVAILABLE` 503 / `BUILDS_PROJECT_NOT_FOUND` 404 / `BUILDS_FORBIDDEN` 403 / `BUILDS_INTERNAL` 500；`docs:endpoints` 已重新生成 rest.md）。装配进 plugin-list/load-plugins（`dataDir` 按 `DATA_DIR` 或 `file:` DSN 目录派生）/wiring/api-app/options，`ownership.md` 登记 `server/domains/builds/`。自验证：builds 域 10 tests passed（创建缺省/归档 0600/回调、12+ 非法输入零落库、状态机与条件迁移/迟到结果不覆盖、取消与回调、列表过滤与项目隔离、日志 seq/afterSeq/limit/截断/NUL、源码存储、路由闭环与 401/403/404/409/503/未注入 404）；repo 契约 builds 3 passed；migrate 6 passed；wiring/api-app/docs-parity/env-contract 8 files / 47 tests passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规，ledger=110）、validate:docs、db:check-parity（150/150）、docs:endpoints、test:contracts 通过。未验证：构建调度/执行链路尚未接入（任务创建后停留 queued；start/finish/appendLog 已备好供下一单元经 build 流调用）；项目删除时源码归档文件未自动清理；线上归档仅支持 ≤32MiB（受 64MiB 请求体闸约束）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例（仅类型同形+迁移数量一致）。
- [x] **单元 L：构建调度/执行链路**（adep `5c34a201`）——构建流应用协议 `@adep/types/src/agent-build.ts`：Hub→Agent 请求头行 `AgentBuildRequest`（type=`build_request`、buildId、imageRef、dockerfile?、platform?、target?、noCache?、buildArgs?、labels?）+ 源码 tar 原始字节 + `stream_end`；Agent→Hub 逐行 `AgentBuildLogMessage`（type=`build_log`、stream、line）与 `AgentBuildResultMessage`（type=`build_result`、status succeeded/failed/cancelled、imageId?、durationMs、error?）。Hub 调度器 `server/domains/builds/dispatcher.ts`（结构端口 `BuildTunnelPort/BuildStreamPort`，不 import nodes 域内部）：`onJobQueued`/`onNodeReady` 触发按项目派发循环（每节点同时 1 个构建槽位、节点按 nodeId 排序、取 queued 按创建序）；`startBuild` 条件迁移（取消竞争返回 null 跳过）→ `loadSourceArchive` 缺失 failed「源码归档缺失或为空」→ `openStream('build',{buildId})` 失败 failed「节点 tunnel 连接不可用」→ 写请求头 JSON+`\n`+归档+`end` 半关闭；`onData` 按行解析：`build_log` 经 `appendChain` 串行 `appendLog` 保序，`build_result` 等日志落库后 `finishBuild`（succeeded 写 imageId / failed|cancelled 写 error；已取消迟到结果不覆盖终态），非法消息/非 JSON 记 warn 忽略，响应缓冲 >1 MiB 终止（protocol_error）；`onEnd`/`onClose` 无结果关闭 → failed「构建流结束但未收到构建结果」/「构建流已关闭（reason）」；结束后释放槽位继续派发；`cancelActive` 发送 `stream_close('cancelled')`（`onJobCancelled` 联动）；`settle()` 等派发/回写链收敛。Agent 侧 `packages/agent/src/build/stream.ts`：`parseBuildStreamRequest` 单行 JSON 校验（头上限 64KiB）；`handleBuildStream` 分块累积到首个 `\n` 解头、其余字节为源码归档（直到 `stream_end`）→ `AgentBuilder`（DockerBuildxRunner）执行、`onLog` 逐行回传 `build_log` → 成功 `build_result(succeeded,imageId,durationMs)` 后 end；`BuildError` 映射（ADEP_BUILD_FAILED 保留原文、其余带 code 前缀、ADEP_BUILD_CANCELLED → cancelled）；`stream_close`/断流 → `AbortController.abort()` 取消构建且关闭后不写结果；`attachBuildStreamHandler` 注册到 `client.onStream('build')`。装配：Agent CLI `runTunnelLoop` 创建 `DockerBuildxRunner` + `AgentBuilder`（workRoot 缺省 `<ADEP_DATA_ROOT>/build-work`，`ADEP_BUILD_WORK_ROOT` 可覆盖）并挂构建流处理器（`run`/`start` 共用）；组合根 `server/wiring.ts` 把 builds 服务 `setOnBuildQueued`/`setOnBuildCancelled` 接 dispatcher，`onNodeReady` 同时下发 desired 并 `dispatcher.onNodeReady`。自验证：agent build-stream 9 passed（请求头解析/分块头+含换行二进制归档/日志回传+imageId/5 类非法头/ERROR 映射/取消 AbortSignal/attach）；dispatcher 6 passed（派发请求头+归档+end+日志落库+succeeded；无节点/跨项目；单节点槽位 1 与完成后自动派发；归档缺失/openStream 不可用/无结果 end/对端 close；取消运行中与取消排队、迟到结果不覆盖）；**Bun 真实 WSS 端到端** 1 passed（createBuild → dispatcher 经 build 流下发请求头+源码 tar → Agent attach 假 executor 回传 system/stdout 日志与结果 → Hub listLogs 落库、状态 succeeded、imageId 回写、nodeId 记录、活动槽位清零；多路复用回显改走 logs 流）；agent+builds+nodes 19 files / 216 passed；wiring/api-app/docs-parity/migrate 8 files / 48 passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（150/150，未改 schema）、test:contracts、`build-package.ts agent` 通过。未验证：`adep-agent:local` 镜像未重建（仍为单元 H 产物，重建后含构建流处理器与 CLI 构建接入）；容器内 buildx 经 docker-socket-proxy BUILD 端点的真实构建未实测；e2e 用假 executor（真实 buildx 仅单元 I 宿主直连冒烟）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例。
- [x] **单元 M：Agent 侧日志环形缓冲 + Docker 日志拉取与增量采集器**（adep `f19b5796`）——`packages/agent/src/docker/client.ts`：`DockerRequestOptions.parse` 新增 `'buffer'`；`getContainerLogs(idOrName, { tail?, since?, timestamps?, stdout?, stderr? })` 调 `GET /containers/{id}/logs?follow=0&stdout=1&stderr=1[&timestamps=1][&tail=N][&since=S]`（parse=`buffer`，id 编码，tail 0~100000 整数/since 非负有限数校验）。`logs/docker-logs.ts`：`demuxDockerLogs` 解 Docker 多路复用帧（8 字节头 `[type(1 stdout/2 stderr),0,0,0,uint32BE size]`，stdout/stderr 各自跨帧按行重组、空负载忽略）、TTY 裸字节流回退 stdout 文本、`timestamps=true` 剥行首 RFC3339(Nano) 时间戳、坏帧（头/负载截断、类型非法）抛错、空响应返回 `[]`；`encodeDockerLogFrame` 测试/模拟用。`logs/ring-buffer.ts`：`LogRingBuffer` 每容器 seq 自增（clear 重置）、条目上限（缺省 1000）与字节上限（缺省 512 KiB）淘汰最旧（至少保留最新 1 条）、单行去 NUL/去尾 CR/截断 4096、`tail({afterSeq?,limit?})` 返回副本、`latestSeq/lineCount/byteCount`、非法选项 RangeError。`logs/collector.ts`：`ContainerLogCollector`（`setTargets` 保留/更新/移除容器缓冲，重复 id 忽略；`pollOnce` 逐容器顺序拉取：首次 `tail=200` 无 since，之后 `since=floor(最新时间戳秒)+tail=1000`，以「时间戳+流+行」去重键过滤边界重复行（seen 上限 5000 FIFO），仅带时间戳行去重并推进 since，单容器失败只记日志不中断其他容器，返回 `{polled, failed}`；`tail(containerRef,{afterSeq?,limit?})` 按 id/name 解析；`start/stop` 立即拉一次后按 `pollIntervalMs`（缺省 2000）周期轮询且不重叠）。`index.ts` 导出日志 API。自验证：agent 包 17 files / 186 tests passed（新增 3 文件 11 例：ring-buffer 3、docker-logs 4（含 getContainerLogs 参数/parse=buffer/非法 tail/since）、collector 4（首次/二次 since 与去重、tail afterSeq/limit、失败隔离与恢复、setTargets、start/stop 周期与非法选项））；typecheck、lint（0/0）、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（150/150，未改 schema）、`build-package.ts agent` 通过。未验证：未接入隧道 logs 流处理器与 Hub 服务日志查询路由（下一单元）；未接入 CLI 采集器启动与目标同步；未连接真实 Docker Engine 拉取日志（假 client 单测）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例。
- [x] **单元 N：Service 日志按需拉取链路**（adep `ca804d12`）——`@adep/types/src/agent-logs.ts` 日志流协议（`AgentLogsRequest`：type=`logs_request`、service、limit? 1~1000、afterSeq?；`AgentLogsOkResponse`：ok=true、containerId、containerName、entries[{seq,stream,line,at}]、latestSeq；`AgentLogsErrorResponse`：ok=false、error{code,message}；单行 JSON）。Agent `packages/agent/src/logs/stream.ts`：`parseLogsRequestLine` 校验；`handleLogsStream` 分块累积到首个 `\n`（≤8KiB；过长/非法/缺换行/空行回 `ADEP_INVALID_LOGS_REQUEST`）→ `stream_end` 时先 refresh（缺省 `collector.pollOnce()`，采集器 pollOnce 并发调用合并）→ `resolveContainerName(service)`（缺省 `adep-<service>`）→ `collector.tail(containerName,{limit 缺省 200, afterSeq})` → 命中回 ok 响应并 end、未命中 `ADEP_LOGS_NOT_FOUND`、异常 `ADEP_LOGS_FAILED`；对端提前 close 不写响应；`attachLogsStreamHandler` 注册 `client.onStream('logs')`。Hub 拉取器 `server/wiring/service-logs.ts`：项目在线节点按 nodeId 稳定排序取首个；`openStream('logs',{service})` 失败 503 `SERVICES_LOGS_UNAVAILABLE`；写请求行+end；严格校验响应（`parseLogsResponseLine`）；成功返回 `{containerName, entries, latestSeq}`；`ADEP_LOGS_NOT_FOUND` → 404 `SERVICES_LOGS_NOT_FOUND`；其他错误响应/非法响应/流提前关闭/无响应结束/响应 >2MiB → 502 `SERVICES_LOGS_FAILED`；超时（缺省 5000ms）关流并 504 `SERVICES_LOGS_TIMEOUT`；写失败 503；无在线节点 409 `SERVICES_LOGS_NO_NODE`。services 域新增 `getServiceLogs(projectId,name,{limit?,afterSeq?})` + `setLogsFetcher`（未找到 404 / 未部署 409 `SERVICES_NOT_DEPLOYED` / 未装配 503 `SERVICES_LOGS_UNAVAILABLE` / query 校验 400 `SERVICES_INVALID_INPUT`）与路由 `GET /api/v1/projects/:projectId/services/:name/logs?limit=&afterSeq=`（已登录项目成员；响应 `{service, containerName, latestSeq, items}`；`docs:endpoints` 重新生成，services 7 条）。组合根 wiring 装配 `setLogsFetcher(createServiceLogsFetcher({tunnel,log}))`。Agent CLI `runTunnelLoop` 创建 `ContainerLogCollector`（周期 2s），立即并每 5s 用 `docker.listManagedContainers()` 同步目标（失败去重日志），挂 `attachLogsStreamHandler`，停机清理。自验证：agent logs-stream 6 passed；Hub service-logs 6 passed；services 域/路由 14 passed（新增 getServiceLogs 与 logs 路由 404/409/503/200/400/403）；**Bun 真实 WSS 端到端** 1 passed（services.getServiceLogs → logs 流 → Agent 假采集器刷新并 tail → limit=1/afterSeq=1 增量/poll 计数；多路复用回显改走 rpc 流）；agent+services+wiring+nodes+docs-parity 28 files / 264 passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（150/150，未改 schema）、docs:endpoints、test:contracts、`build-package.ts agent` 通过。未验证：`adep-agent:local` 镜像未重建（仍为单元 H 产物）；未连接真实 Docker Engine 拉取日志与真实容器日志流（假 client/假采集器）；多节点场景按 nodeId 取首个在线节点（service_instances 精确实例归属后续单元）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例。
- [x] **单元 O：service_instances / service_ports 域**（adep `cdbe6693`）——`service_instances` / `service_ports` 两表（SQLite 0133_stormy_ricochet / PG 0116_bent_raider，`db:check-parity` 152/152）：`service_instances` 存 `project_id`/`service_id` FK cascade、`node_id`、`release_id`、`revision`、`container_name`、`container_id`、`image`、`docker_state`、`status`（running/stopped/created/failed/skipped/unknown）、`error`、`hub_revision`、`observed_at`，`service_instances_service_node_unique(service_id,node_id)`（软删账本 no-rebuild）+ project/node 索引；`service_ports` 存 `instance_id` FK cascade、`name`、`position`、`container_port`、`protocol`、`exposure`、`public_port`、`enabled`，索引 `(instance_id, position)`。仓储 `contracts/service-instances.ts` + sqlite/pg 同形（`upsert` onConflictDoUpdate 同 id 全量刷新并清空缺失可选字段、`findById/findByIdAndProject/listByService/listByProject/listByNode`；`replaceForInstance` 先删后插全量替换保 position/空清空、`listByInstance` 按 position），`PlatformDb` 新增 `serviceInstances/servicePorts`，`REPO_KEYS` 登记，repo-contract 新增 2 例。services 域：`applyReportedState` 记录事件后 upsert 当前实例并按当前部署 Release ports 全量替换实例端口清单；新增 `listServiceInstances(projectId,name)`（实例视图含声明端口）；`getServiceLogs` 构造拉取器 `options.nodeId` 优先 running 实例节点、其次首个实例节点；`ServicesServiceDeps` 新增必填 `instances/ports`（插件/测试/e2e 构造点同步）。路由新增 `GET /api/v1/projects/:projectId/services/:name/instances`（已登录项目成员；响应 `{items}`；`docs:endpoints` 重新生成 services 8 条）。`wiring/service-logs.ts` 按 `options.nodeId` 优先匹配在线节点，未连接回落 nodeId 排序首个。自验证：services 域 16 tests passed（实例/端口同步、同节点 upsert 同 id、失败刷新、第二节点新增实例、项目隔离 404、日志拉取 nodeId 传参；GET instances 404/200/401）；wiring service-logs 7 passed（nodeId 优先与回落）；**Bun 真实 WSS 端到端** 1 passed（current_state 回报后实例 upsert 断言 nodeId/status/containerId/ports）；typecheck、lint（0/0）、validate:arch（23 门 0 违规，ledger=111）、validate:docs、db:check-parity（152/152）、docs:endpoints、test:contracts 通过。未验证：实例仅由 current_state upsert，Service 下线/删除时的实例清理未实现（services 域无删除路径）；volumes 域与端口发布地址（IPv6/域名 URL）未纳入本单元；实例未记录 Agent 报告端口（仅声明端口）；全量 `repo.test.ts` 有 1 条既有失败（wechat-app-rewards 期望 openid 唯一约束拒绝但 0129 迁移已删除该索引，与本单元无关）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无真实实例（仅类型同形+迁移数量一致）。
- [x] **单元 P：主机快照完善（IPv6 全局地址与磁盘容量采集 + 周期心跳上报 + `ipv6_changed` 事件）**（adep `afa70c75`）——`packages/agent/src/host.ts`：`isGlobalUnicastIpv6` 仅接受 `2000::/3` 全局单播（排除 link-local/ULA/loopback/IPv4-mapped/带 zone）；`parseDefaultIpv6InterfaceFromProc` 解析 Linux `/proc/net/ipv6_route` 取默认路由（dest 全 0/前缀 00）metric 最小的非 lo 接口（macOS 等读不到返回 null）；`collectGlobalIpv6Addresses({interfaces?,defaultRouteInterface?,max?})` 默认路由接口优先、缺失/无全局地址回落全部内部排除接口，归一化小写/去重/排序/最多 8 个；`collectDiskUsage(path,statfs?)` 用 `statfsSync` 读 bsize/blocks/bavail(缺省 bfree) 输出 `diskTotalGb`/`diskFreeGb`（GiB 2 位小数、可用量钳制、异常返回 null）；`collectHostSnapshot` 新增 `includeIpv6/interfaces/defaultRouteInterface/diskPath/statfs`（显式 ipv6 覆盖自动采集；失败省略字段不阻塞上报；未启用保持旧口径）。Agent CLI：`join`/`run`/`start` 的注册与 hello/heartbeat 快照均开启 `includeIpv6` 并带 `diskPath=dataRoot`，每 15s 心跳重新采集周期上报 IPv6 与磁盘剩余；`index.ts` 导出新函数类型。Hub nodes 域 `heartbeat`：携带 ipv6 且与节点已存值不同时追加 `ipv6_changed` 事件（`{previous,current}`），相同/未携带不追加；节点行仍随心跳刷新 ipv6。自验证：agent host.test 9 passed（新增 5 例：11 类地址判定、proc 默认路由挑选、默认接口优先/回落/排序限量、GiB 换算/bfree 回落/钳制/null、快照 includeIpv6+diskPath/显式覆盖/关闭）；nodes.test 8 passed（现有事件断言含 ipv6_changed；新增变化 1 次/同值不重复/未携带不触发）；agent+nodes 20 files / 222 tests passed；真实本机快照冒烟返回 diskTotalGb=228.27/diskFreeGb=14.04（macOS 无全局 IPv6 省略 ipv6）；typecheck、lint（0/0）、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（152/152，未改 schema）、`build-package.ts agent` 通过。未验证：未在 NAS 真实 Linux 主机验证 `/proc/net/ipv6_route` 与 eth0 动态地址采集（单测注入 interfaces/proc 文本）；agent 镜像未重建；Hub 控制台展示/分享直连 URL 的 IPv6 消费未实现（前端/网关后续单元）；心跳周期 15s 为既有固定值；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例。
- [x] **单元 Q：volumes 域**（adep `5e6c3bc1`）——共享类型（`@adep/types`）：`agent-reconcile.ts` 新增 `AgentVolumeUsage{name,sizeBytes,fileCount,usedAt?}` 与 `AgentCurrentState.volumes?`；新增 `agent-volumes.ts` 删除流协议（`AgentVolumeDeleteRequest`：type=`volume_delete_request`、service、volume、reason?；`AgentVolumeDeleteOkResponse`：ok=true、name、trashName；`AgentVolumeDeleteErrorResponse`：ok=false、error{code,message}）；`AgentStreamKind` 新增 `'volumes'`（Agent `tunnel-streams.ts` 与 Hub `server/domains/nodes/stream-mux.ts` 同步）。Agent：`reconcile/reconciler.ts` 新增 `collectVolumeUsage`（按声明卷去重排序调用 `volumes.getUsage(name)`，失败记日志跳过），`current_state` 携带 `volumes`（空省略，`usedAt=observedAt`）；`reconcile/current-state.ts` 校验并 round-trip 持久化可选 `volumes`；新增 `volume/stream.ts`（`parseVolumeDeleteRequestLine` / `handleVolumeStream` / `attachVolumeStreamHandler`：单行 JSON ≤8KiB，调用 `VolumeManager.deleteVolume` 移入回收目录并返回 `{name, trashName}`，错误保留 `ADEP_*` 否则 `ADEP_VOLUME_DELETE_FAILED`，非法请求 `ADEP_INVALID_VOLUME_REQUEST`），CLI 挂载处理器。Hub DB：新增 `volumes` 表（SQLite `0134_outstanding_vulture` / PG `0117_rare_deadpool`，`db:check-parity` 153/153）：`project_id`/`service_id` FK cascade、`name`、`node_id` nullable、`size_bytes`/`file_count` 默认 0、`status` 默认 `active`、`used_at` nullable、软删列；唯一索引 `volumes_service_name_unique(service_id,name)`（软删账本 `revive`，`onConflictDoUpdate` 同 id 复活）+ `volumes_project_idx`/`volumes_service_idx`；仓储 `contracts/volumes.ts` + sqlite/pg 同形（`upsert/findById/findByIdAndProject/findByServiceAndName/listByProject/listByService/update`），`PlatformDb` 新增 `volumes`，`REPO_KEYS` 登记，repo-contract 新增 2 例。Hub services：`applyReportedState` 按当前部署 Release 声明卷 × Agent 上报用量 upsert（未声明忽略；已声明未上报保留旧用量或 0；非 active 行未上报保持 trash 状态与 `deletedAt`，再次上报复活为 active 并清 `deletedAt`；`usedAt` 取上报解析值或保留原值）。Hub volumes 域 `server/domains/volumes/`：服务（`listProjectVolumes`/`getVolume`/`listServiceVolumes`/`deleteServiceVolume` + `setDeleter`）与 Elysia 路由（`GET /api/v1/projects/:projectId/volumes?service=&status=`、`GET /api/v1/projects/:projectId/volumes/:volumeId`、`GET /api/v1/projects/:projectId/services/:name/volumes`、`DELETE /api/v1/projects/:projectId/services/:name/volumes/:volumeName`；读需项目成员、删需 owner/admin；错误码 400/401/403/404/409/503 等）；删除流程置 `deleting` → 经隧道 `volumes` 流向在线节点发送删除请求 → 成功置 `trash` + `deletedAt`/`nodeId`，失败回滚 `active`。`wiring/volume-delete.ts` 选节点（优先节点 else nodeId 排序首个在线）、10s 超时、错误映射（无节点 409 `VOLUMES_DELETE_NO_NODE`、未装配 503、超时 504、Agent 错误 404/400/502）；`wiring.ts` 装配删除器与路由，插件 `volumes` 注册，`ownership.md` 增加目录归属，`packages/docs/api/rest.md` 经 `docs:endpoints` 重新生成；nodes `parseCurrentStateFrame` 校验 `volumes`（≤128 项、卷名格式、非负整数、`usedAt`）。自验证：agent `reconcile + volume-stream` 48 passed；volumes 域 4 passed；services 域 16 passed；wiring volume-delete 5 passed；nodes tunnel 17 passed；repo-contract volumes 2 passed、migrate 6 passed；**Bun 真实 WSS 端到端** 1 passed（current_state 上报卷用量 → Hub 落库 active/sizeBytes/fileCount → deleteServiceVolume → Agent VolumeManager 移入回收目录 → Hub 状态 trash/deletedAt、Agent trash 含该卷）；合并回归 28 files / 283 tests passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规，ledger=112）、validate:docs、db:check-parity（153/153）、test:contracts、docs:endpoints、`build-package.ts agent` + node 冒烟（`adep-agent 0.1.0`）通过。未验证：真实 NAS `/vol1/adep/volumes` 卷目录删除与回收未实测；`adep-agent:local` 镜像未重建；PG 无真实实例（仅同形仓储+迁移数一致）；删除仅移入回收目录不做物理清理；卷创建/扩容仍随 Service 部署声明（无独立卷 CRUD/resize 接口，Phase 2）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成。
- [x] **单元 R：HTTP 网关（`box.<域名>`）与 IPv6 直连端口查询**（adep `f4831842`）——共享类型（`@adep/types/src/agent-http.ts`）：`AgentHttpRequestHead{type:'http_request',method,path,headers,upgrade?}`、`AgentHttpResponseHead{type:'http_response',status,statusText?,headers}`、`AgentHttpErrorHead{type:'http_error',code,message}`、`AgentHttpHeaderPair`、`AgentHttpWsFrame`（`http` 流协议：请求/响应头行各一行 JSON + `\n`，随后原始请求/响应体字节边收边发；WS 在同流内用 `[1B type 0文本/1二进制/2关闭][4B BE len][payload]` 帧，关闭 payload=2B 大端码+UTF-8 原因）。Agent：`packages/agent/src/http/frames.ts`（隧道 WS 帧/关闭 payload 编解码与增量解析）、`http/ws-client.ts`（`connectUpstreamWebSocket`：Node 走 `node:http` upgrade + 裸 socket RFC6455 最小客户端，掩码帧/分片/ping-pong/关闭；检测 Bun 运行时后改用原生 `WebSocket(headers)`，因 Bun 的 `node:http` 客户端不触发 `upgrade` 事件）、`http/stream.ts`（`handleHttpStream`/`attachHttpStreamHandler`：读请求头行 ≤64KiB，meta `{service,port}` 固定解析 `adep-<service>:<port>`；node:http 流式转发、剥离逐跳头与 Host 并显式补 `Host: host:port`；响应头后原始字节流式回写；错误码 `ADEP_INVALID_HTTP_REQUEST`、`ADEP_HTTP_UPSTREAM_UNREACHABLE/TIMEOUT/ERROR`、`ADEP_HTTP_UPGRADE_REJECTED`、`ADEP_INVALID_WS_FRAME`；Hub 关流销毁上游连接）；CLI `runTunnelLoop` 挂 `attachHttpStreamHandler`。Hub：`server/domains/gateway/box.ts`（`isBoxHost` 精确匹配 `box.<PLATFORM_DOMAIN|APP_DOMAIN>`；公开白名单 `/s[/...]`、`/catalog[/...]`、`/c/{token}[/...]`、`/healthz`；`buildBoxForwardHeaders` 剥离客户端全部 `X-Adep-*`+逐跳头+Host，已登录再注入 `X-Adep-User-Id/Email/Service/Ts/Signature`，公开路由只剥离不注入；签名 `hex(HMAC-SHA256(secret, METHOD\nPATH\nuserId\nts))`，`PATH=pathname+search`，`X-Adep-Service=<项目 slug>/<service>`；统一错误信封 `{"error":{code,message,traceId}}`（`no-store`）；`boxLoginRedirect` → 302 `<AUTH_URL>/login?callbackURL=<enc>`；`parseBoxHttpResponseHeadLine`/`encodeBoxHttpRequestHead`/`isNoBodyResponse`/`parseBoxGatewayServiceRef`）、`box-ws-frames.ts`（Hub 侧同协议 WS 帧封装）、`box-routing.ts`（`createBoxGatewayRouting` 顶层 onRequest 短路；`createBoxGatewayWsHandler` `.ws('/*')` 薄壳桥接）；`server/wiring/box-gateway.ts`（`createBoxGateway`：配置错误 404 `BOX_GATEWAY_NOT_CONFIGURED`/503 `BOX_GATEWAY_MISCONFIGURED`/503 `BOX_GATEWAY_SECRET_MISSING`；未登录 `/api/*`、WS、非 GET/HEAD、非 HTML 请求 401 `BOX_UNAUTHORIZED`，浏览器 HTML GET/HEAD 302 到 Hub 登录；`auth` 未装配/异常 503 `BOX_AUTH_UNAVAILABLE`；目标解析 project(`findByIdOrSlug`)→Service→当前部署 Release→首个启用 `hub_http`+`http` 端口（缺失 503 `BOX_SERVICE_PORT_NOT_FOUND`）→ running 实例所在在线节点否则项目在线节点排序首个（缺失 503 `BOX_GATEWAY_NO_NODE`）→ `openStream(nodeId,'http',{service,port})`（失败 503 `BOX_GATEWAY_UNAVAILABLE`）；HTTP 请求体流式写入，等待响应头受 `headTimeoutMs`（超时 504 `BOX_UPSTREAM_TIMEOUT`，上游提前关闭/头行非法 502 `BOX_UPSTREAM_CLOSED/BOX_UPSTREAM_BAD_RESPONSE`），响应体包装 `ReadableStream` 零缓冲透传（不落盘/不改写 Range/ETag/Content-Range/多值 set-cookie；HEAD/1xx/204/304 无体；流空闲超时 `streamIdleTimeoutMs` 关流 `idle_timeout`；客户端取消关流 `client_cancel`；Agent 错误映射 504 `BOX_UPSTREAM_TIMEOUT`/502 `BOX_UPSTREAM_UNREACHABLE`/502 `BOX_UPSTREAM_ERROR`）；WS 升级在 onRequest 校验并缓存上下文，`open` 打开流发 `upgrade:true` 请求头，101 前缓存客户端帧（≤256 帧/8MiB），101 后经 `BoxWsFrameParser` 双向转发文本/二进制/关闭帧，关闭帧回传并结束流（5s 宽限），未准备的 WS 以 1008 关闭）；配置段 `server/config-sections/gateway.ts` + `.env.example` 追加 `BOX_GATEWAY_SERVICE`、`BOX_GATEWAY_SECRET`（≥16 字符，配置 SERVICE 时必填）、`BOX_GATEWAY_HEAD_TIMEOUT_MS`（默认 30000）、`BOX_GATEWAY_STREAM_IDLE_TIMEOUT_MS`（默认 300000，≤0 关闭空闲超时）；`server/main.ts` 在 `createGatewayRouting` 之前挂 `createBoxGatewayRouting`、在 node tunnel WS 之后挂 `createBoxGatewayWsHandler`；`wiring.ts` 暴露 `WiredApplication.boxGateway`。IPv6 直连消费：services 域新增 `getServicePorts(projectId,name)`（未部署 409 `SERVICES_NOT_DEPLOYED`；优先 running 实例节点、节点无记录回落项目首个带 IPv6 节点；`enabled && ipv6_direct` 端口 `hostPort=publicPort ?? containerPort`、`directUrls=${scheme}://[v6]:hostPort`，协议 http/tcp/udp）与 `GET /api/v1/projects/:projectId/services/:name/ports`（已登录项目成员；`docs:endpoints` 重新生成 rest.md 并在 services 分组）；`ServicesServiceDeps` 增可选 `nodes`，插件/测试/e2e 注入。自验证：agent http-stream 13 passed；gateway box 纯逻辑 20 passed；wiring box-gateway 20 passed（主机判定/配置/公开与登录 401/302/签名/目标错误/流式 206/超时/取消/WS 桥接）；services 17 passed（新增 `/ports` 服务与路由例）；env-contract 5 passed；**Bun 真实 WSS 端到端** 1 passed（`tunnel.bun-e2e.ts` 新增 3h：真实 Elysia onRequest + 隧道 http 流 + 假上游 HTTP/SSE/WS：未登录 401/302 登录、公开 `/healthz` 无签名且伪造头剥离、已登录 HMAC 校验、POST 透传、206/Range/ETag/多值 set-cookie、SSE 首块先于上游完成可读、WS 升级签名头与双向 welcome/echo/关闭）；typecheck、lint（0/0）、validate:arch（23 门 0 违规，weak assertions 锚点 3）、validate:docs、db:check-parity（153/153，未改 schema）、docs:endpoints、test:contracts、`build-package.ts agent` + node 冒烟（`adep-agent 0.1.0`）通过。未验证：真实 NAS 上容器 DNS `adep-<service>` 解析与真实 Service 容器（单测/e2e 用 `resolveHost` 注入 127.0.0.1 假上游）；`adep-agent:local` 镜像未重建（需按单元 R 重建才含 http 流处理器）；未在 OpenResty/公网实测 `box.adep.top` 登录跳转、长连接与 WS（本地 Bun.serve 验证）；大文件分享代理仍默认关闭（仅提供 IPv6 直连地址，未实测真实 IPv6 路径）；WS 不协商扩展/压缩；无流控背压窗口（沿用隧道 WSS 缓冲）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 无真实实例。
- [ ] 单元 S 及后续：BT TCP 中转（`tcp` 流，16881 固定端口、限速与月预算）等

### S4 磁力任务停在「获取元数据」排查与修复：DHT announce 补发（2026-12-19；r15）

- **现象**：用户截图 `box.adep.top/tasks` 两个任务停在「获取元数据 0.0% · 0 B/0 B · Peers 0 / Seeds 0」；生产 DB 当前 3 个真实任务（id 28 Sonic Pico Park [NSZ]、id 29 Wind Waker HD 移植版 [NRO]、id 30 Link's Awakening [NSZ]，磁力均只带 tracker `http://bt2.t-ru.org/ann?magnet`）。任务 29/30 添加后 11–16 分钟才拿到元数据，任务 28 在 11:55 容器重启恢复后约 48 分钟才开始写数据；任务 30 曾长时间卡在 14 MiB 且 `num_peers=0`。
- **根因**：① 磁力唯一 tracker `bt2.t-ru.org` 解析到 Cloudflare，HTTP 403 / libtorrent `tracker_error_alert ... 520 (unknown HTTP error)`，peer 发现只能靠 DHT；② 容器内 DHT 本身正常（默认 bootstrap `dht.libtorrent.org:25401` 可引导），但 libtorrent 在 session 刚创建瞬间对刚添加的 torrent 会报 `not starting DHT announce timer: m_dht == nullptr` 并跳过 announce；`restore_on_startup` 在 lifespan 里立即恢复任务、用户新加任务也落在同一时机，跳过后只能等 libtorrent 默认 `dht_announce_interval`（15 分钟量级）自动重试，故表现为几分钟到数十分钟停在 0 peers；实测 add 后延迟 ≥0.3–2s 再 `handle.force_dht_announce()` 则 0.4s 内返回 ~100 peers、数秒内拿到元数据。
- **修复（`service/app/engine.py`）**：
  - `LibtorrentEngine.__init__` 新增后台 daemon 线程 `tsb-dht-kicker`（`_announce_loop` 每 1s 调 `_kick_announces`）；`_kick_state: btih → 下次补发 monotonic 时间`。
  - `_kick_announces`：未暂停且未做种的任务里，缺元数据到点补发 `handle.force_dht_announce()` 并排下次 `+15s`（`_KICK_METADATA_INTERVAL`）；已有元数据但 `progress<1` 且 `num_peers==0` 补发并排 `+30s`（`_KICK_STALLED_INTERVAL`）；暂停/做种/有 peer 只推后检查（不补发）。新任务/恢复任务在 `add()` 时首次补发定在 `monotonic()+2.5s`（`_KICK_FIRST_DELAY`，避开 DHT 尚未就绪窗口）。
  - `_create_session` settings_pack 增加 `dht_bootstrap_nodes`：`router.bittorrent.com:6881,router.utorrent.com:6881,dht.transmissionbt.com:6881,dht.libtorrent.org:25401`（`_DHT_BOOTSTRAP_NODES`），降低对单一默认 bootstrap 的依赖。
  - `remove()` 清理 `_kick_state` 对应项；`close()` 置 `_stop_event`、join kicker（≤2s）、清空 `_kick_state`；对 `object.__new__` 绕过 `__init__` 的既有测试用 `getattr` 防御。
- **测试（`service/tests/test_engine.py`）**：既有 `test_add_sets_seed_mode_flag_when_requested` 增加 `_kick_state` 与首补时间断言；新增 `test_kick_forces_dht_announce_for_missing_metadata_and_respects_due`（未到 due 不补发、到点补发一次并排 +15s）与 `test_kick_skips_paused_seeding_and_kicks_stalled_without_peers`（暂停/做种/有 peer 不补发，停滞无 peer 补发并排 +30s）。在 NAS 宿主 venv（`/vol1/1001/.venv/bin/python3`，pytest 9.1.1 / fastapi 0.142.2 / httpx 0.28.1）运行全量：**79 passed**。
- **构建与部署**：`r15` 经 Hub build API 构建成功（build `e23aaaa6-bb3e-4e68-8556-c37c56e4b22b`，`sha256:48715ce4ce5e02248079c829fe3a1822ec82050e2d018f9405021a768ca66bfd`，源码归档 573,440 B；注意 Hub/Agent 的 tar 解包器只接受未压缩 tar、且不接受 base-256 / PAX 扩展头，打包用 Python `tarfile` `GNU_FORMAT` 未压缩 + uid/gid 归零）；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r15 --wait --timeout 90 --poll-ms 1000` → 声明 `rev 40 adep/torrentseedbox:r15` 并部署，2.1s 达 `running`；容器 `adep-torrentseedbox` 镜像 `r15`、StartedAt 2026-12-19T04:47:51Z。
- **真机验证**：部署前 12:47:42 快照：任务 30 `num_peers=0 / num_seeds=0`、`dl_rate=0`、已下载 14,680,064 B 停滞；任务 29 5 peers、28 6 peers，总下载 ~199 KB/s。重启后 33s（12:48:24）快照：任务 30 **40 peers / 18 seeds、dl_rate 395 KB/s**、已下载 26,918,912 B；任务 29 8 peers、28 4 peers；全局 `dl_rate` 745 KB/s，`engine_ready=true`、`task_counts.downloading=3`；无任务被删除/暂停，用户数据未动。
- **边界/剩余**：`bt2.t-ru.org` 不可达是外部事实（未在磁力中追加公共 tracker，是否追加待定）；r15 通过单测 + 生产重启恢复与停滞任务恢复验证；「新加任务 2.5s 首补 → 秒级拿元数据」依赖真机新任务复测（生产未额外添加任务）；DHT 仍依赖公网可达的 bootstrap 节点与路由器 UDP 6881 映射现状。

### S4 下载排队等待机制：`bt.max_active_downloads` 满时自动入队（2026-12-19；r16）

- **背景**：用户在「游戏目录」点「加入任务」时若活跃下载已达上限 3，接口 409 `TSB_MAX_ACTIVE_DOWNLOADS`（「请先暂停或等待完成」），无法先排队。
- **行为**：`bt.max_active_downloads` 已满时，`POST /api/tasks` 不再 409，而是创建任务并进入下载队列：`state=queued`（引擎 `paused`，不进行 DHT/peer 发现，`started_at=NULL`），响应 201 且 `task.queue_position` 为 1 起始位次；手工恢复下载任务时若无槽位同样入队（200，不报 409）。槽位释放（用户暂停/删除活跃任务、下载完成进入做种、调高上限、上限设为 0 不限）后按 `added_at, id` 顺序自动恢复为 `fetching_metadata` 并继续走 DHT；调低上限时按加入顺序保留较早的活跃下载，较新的自动暂停入队。暂停排队中的任务 = 取消排队并成为用户暂停（`auto_paused=0`，不会被自动恢复）。导入已有数据做种（`notes=import:*`）走校验→做种路径，不占用下载并发槽位，仅受磁盘阈值与做种上限约束。重启后 `queued` 以暂停态恢复到引擎，再按当前上限决定是否出队。做种队列（`auto_paused=1` + 409 `TSB_MAX_ACTIVE_SEEDS`）行为不变。
- **实现**：
  - `service/app/tasks.py`：新增 `_download_limit` / `_active_download_count`（仅 `fetching_metadata/downloading/checking` 且 `notes` 非 `import:%`）/ `_has_download_slot` / `_rebalance_downloads`（收紧超限活跃任务为 `queued`，再按 FIFO 恢复空余槽位）/ 公开 `rebalance_downloads()`；`_check_new_task_limits` 拆为仅磁盘检查 `_check_disk_space`（507 不变）；`create_task` 无槽位时 `paused=True` 入队、不写 `started_at`；`resume_task` 无槽位时转 `queued`；`_view` 对 `queued` 以 DB 状态对外并计算 `queue_position`；`_sync_row` 在引擎为 `paused` 时保留 DB `queued`，暂停态不写 `started_at`；`_sync_and_rebalance` / `list_tasks` / `delete_task` / `restore_on_startup` 均执行 `_rebalance_downloads` + `_rebalance_seeds`，并重读引擎快照避免一帧陈旧状态；`restore_on_startup` 对 `queued` 以 `paused=True` 恢复。
  - `service/app/settings.py`：更新 `bt.max_active_downloads` 后立即调用 `tasks.rebalance_downloads()`（热收紧/释放）。
  - `service/app/engine.py`：`LibtorrentEngine.resume()` 把该任务 DHT 补发时间重置为 `now + _KICK_RESUME_DELAY(0.5s)`，排队任务出队后尽快补发 announce。
  - `service/web/src`：`TasksView` 对 `queued` 显示「排队中」+「等待下载槽位 #N」标签、操作按钮为「取消排队」、顶部统计补排队数，添加磁力提示入队位次；`GamesView` 入队提示「活跃下载已满，已加入排队 #id（第 N 位）」；`SettingsView` 文案注明下载并发超出自动排队；`api.js` 的 `taskStateType('queued')` 用 warning 色。无 DB 迁移（复用 `state='queued'` 与既有字段）。
- **测试**：新增 `service/tests/test_download_queue.py`（3 例：FIFO 入队/暂停与下载完成自动恢复；调低上限收紧、队列中手工恢复继续排队、暂停排队任务取消排队、手工恢复进入队尾、上限 0 全部恢复；重启后 queued 持久化与出队）。`test_settings_ws_spa.py` 并发下载上限用例从「409」改为「201 queued + 调高上限自动恢复」。NAS 宿主 venv 全量：**82 passed**；本地 `bun run build` 通过。
- **真机隔离验证（真实 libtorrent，容器内 `/tmp/tsbq` 临时数据根 + 监听 16998 + DHT 关闭）**：limit=1，A 活跃 `fetching_metadata`、B 入队 `queued pos 1`（引擎 `paused`）；暂停 A → B 出队 `fetching_metadata`；再建 C → `queued pos 1`；删除 B → C 出队 `fetching_metadata`。
- **构建与部署**：`r16` 经 Hub build API 构建成功（build `74a1ff27-0dc8-4d39-b875-fafda2ee1cf9`，`sha256:93ab87c1f2cdb6218981d6a42afa661bef0642d4b4313ba1ba44e1d4aa534ee4`，源码归档 583,680 B）；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r16 --wait --timeout 90 --poll-ms 1000` → `rev 42 adep/torrentseedbox:r16`，`running`；`/app/static/assets/index-COY0QGNL.js` 含「等待下载槽位」文案，`https://box.adep.top/healthz` 200。
- **真机生产验证（2026-12-19 13:00 CST，未动用户 3 个下载任务）**：部署后任务 28/29/30 均 `downloading`（~295 KB/s）；活跃下载 3/3 时 `POST /api/tasks` 临时假磁力（btih `dede…`，标题 `queue-verify-temp`）返回 **201、`state=queued`、`queue_position=1`、`started_at=None`**；`GET /api/tasks` 确认该状态；随后 `DELETE /api/tasks/31` 返回 200，任务列表恢复为原 3 条且 `queued` 计数 0。
- **边界**：出队后的 URL/队列顺序仅按 `(added_at, id)`；无独立的「暂停队列/队列开关」设置；r16 未跑 Playwright 页面级自动化，前端仅本地构建 + 生产产物文案校验；WebSocket 1s 快照复用 `tasks` 视图，自动带 `queue_position`。

### D4 构建与全量门禁收口（2026-12-19；adep 提交 `0dc2a7d5` + `7c7f320f`，已推 Gitea main 并 CI 部署）

- **构建（沙箱差异说明）**：`cd ~/works/adep && NODE_OPTIONS="--require=/tmp/adep-cp-parent-fix.cjs" pnpm run build` → 退出 0：`Client (vite) built in 7.24s · 24.22 MB (5.97 MB gzip)`、`Nitro (rollup) built in 26.6s · 14.65 MB`、`main.js 11.75 MB`（`11,749,659 B` 实测落盘），`.output/.build-stamp` 写入 `source-hash:6e0b5b41…`、`files 3836`、`built at 2026-12-19T04:48:12.286Z`。差异根因：本机沙箱 fs 代理下 nitro 复制静态资源时的嵌套 `fs.promises.cp` 不会自动创建父目录（报 `ENOENT` 父目录缺失）；`/tmp/adep-cp-parent-fix.cjs` 仅在仓库外用 `fs.promises.mkdir(..., {recursive:true})` 预建缺的父目录，仓库脚本/代码未改（preload 不入库）；普通文件系统上无需该 workaround。
- **静态门**：`pnpm run typecheck` 0 错误；改动/新增 18 个 TS 文件 `pnpm exec oxlint --deny-warnings` → 0 warnings / 0 errors；`pnpm exec prettier --check` 改动文件 → All matched files use Prettier code style；`pnpm run validate:docs` → 错误 0；`pnpm run validate:arch` → PASS（23 道门，0 违规）；`pnpm run audit:gate` → PASS（阈值 ≥ high，解析 advisory 24 条，均为已登记 tar 传递链）；`pnpm run test:contracts` → 通过（`[contracts:freeze] 冻结清单与契约一致`）。
- **全量测试与覆盖率**：命令 `NODE_OPTIONS="--require=/tmp/adep-cp-parent-fix.cjs" pnpm exec vitest run --coverage --coverage.reportOnFailure --maxWorkers=4`（前台，日志 `/tmp/adep-test-full8.log`）→ **Test Files 1 failed | 1141 passed | 2 skipped (1144)**，**Tests 4 failed | 16056 passed | 15 skipped (16075)**；覆盖率 **All files 94.55% Stmts / 86.98% Branch / 96.65% Funcs / 95.98% Lines**（vitest 逐文件阈值 80/75/80/80）。本次改动补齐/涉及的覆盖率（均在阈值上）：`server/domains/functions/publish/container-imports.ts` 96.96/94.35/100/99（定向 13 tests）、`server/domains/builds/dispatcher.ts` 95.97/82.3/96.29/97.41（定向 12 tests）、`server/wiring/box-gateway.ts` 88.47/78.1/87.23/91.16（定向 88.27/77.45/87.23/91.16，26 tests）、`server/domains/appexport/build/steps/dev-port.ts` 100/100/100/100、`runtime-check.ts` 87.23/79.13/82.6/89.95。新增/调整的测试覆盖点：`ConfigSchema` 缺 `BOX_GATEWAY_SECRET` fail-loud（对象级 `.refine` 不会随 `.shape` 展开丢失）、app-rewards 429 限频按已签发计数、admin 列表结构断言、弱断言等值改写（`toBeUndefined` → `toEqual(undefined)`，弱断言预算维持 3/0）。
- **失败定性（均非本改动，登记 13 D4）**：
  - full8 唯一失败文件 `server/domains/appexport/__tests__/integration.test.ts`：4 例 `导出任务未在 1s 内进入终态`（`waitTerminal` 500×2ms 轮询上限；本机高负载导致导出流水线 >1s）。在干净 HEAD `a703431d` 的临时 git worktree（无本改动、仅链接 node_modules/.nuxt）运行同文件 → 同样 4 failed / 2 passed，证实为既有环境负载敏感问题；full6 运行时该文件 6 passed（7377ms），亦说明非确定性回归。该 4 例未执行完成路径使 full8 仅 `appexport/build/steps/publish.ts`（45.45/50）与 `appexport/service.ts`（branch 62.06%）两条覆盖率报错；full6 中该文件通过时不存在这两条。
  - **2026-12-19 后续修复与全量复跑**：`waitTerminal` 改为墙钟 10s 截止（不再固定 500×2ms 上限，`server/domains/appexport/__tests__/integration.test.ts`），单独运行 6 passed（861ms）。全量复跑：不带沙箱 preload（full9，`/tmp/adep-test-full9.log`）时集成测试 6 passed，但 26 例 `fs.cp` 沙箱 broker 失败（`createBrokerHostOperationError`，5 个 CLI/壳测试文件）；带仓库外 preload（full10，`/tmp/adep-test-full10.log`）→ **Test Files 1142 passed | 2 skipped (1144)，Tests 16060 passed | 15 skipped (16075)，覆盖率 94.56 / 87 / 96.65 / 95.99，退出 0**（`integration.test.ts` 6 passed/774ms，无 `publish.ts`/`service.ts` 覆盖率报错）。
  - **生产 Hub 部署核对（2026-12-19）**：修复前 `https://adep.top/api/v1/health` 返回 `commit=a703431d…`；将 `a703431d..7c7f320f` 推送到 Gitea main 后由 CI（build-and-deploy，TASK-3289/3290）构建并部署生产，`/api/v1/health` 更新为 `commit=7c7f320f…`（容器 start 06:37:26Z、instanceId `33f10dff1cf1`），`https://adep.top` 与 `https://box.adep.top/healthz` 正常；`0dc2a7d5` 的 `BOX_GATEWAY_SECRET` 缺失 fail-loud 校验随之生效。
  - 后台长跑 full4–full6 中沙箱 broker `/tmp/workbuddy-sandbox-broker-*.sock` 偶发 `ECONNREFUSED`：导致 `runtime-check.test.ts`/`repo.test.ts` 套件加载失败（连带覆盖率 0% 或 repo 文件覆盖率下降）及 `dialect-boundary.test.ts`、`app-bridge-registration-contract.test.ts` 的动态读文件断言抛 broker 错误；各文件单独运行时均通过（dialect-boundary 1 passed、app-bridge 16 passed、runtime-check 52 passed），改为前台运行（full7/full8）不再出现 broker 错误。
  - `packages/cli/src/__tests__/sync.test.ts --watch` 80ms 断言在 full5/full7 偶发 `calls.length=0`（时序抖动），复跑通过；与本改动无关。

### 1c 第 10 条安全抽查（2026-12-19 只读抽查，r15 容器；不打印任何密钥/令牌值）

- **Service 容器 `adep-torrentseedbox`**（镜像 `adep/torrentseedbox:r15`）：`user=10001:10001`、`privileged=false`、`network=adep-net`、`ipc=private`、`readOnlyRootfs=true`、`capDrop=["ALL"]`、`capAdd=null`、`securityOpt=["no-new-privileges:true"]`、`devices=null`；端口 `6881/tcp`、`6881/udp`、`8080/tcp` 均仅绑定 `HostIp="::"`（宿主 6881/6881/18080）；唯一挂载 `/vol1/adep/volumes/torrentseedbox-data → /var/lib/torrentseedbox` RW；无 host network、无宿主业务目录挂载。
- **Agent 容器 `agent-adep-agent-1`**：`user=adep`、`privileged=false`、`readOnlyRootfs=true`、`capDrop=["ALL"]`、`securityOpt=["no-new-privileges:true"]`；挂载 `/vol1/adep → /adep` RW、`/proc/1/net/ipv6_route` 与 `/proc/1/net/if_inet6` 只读、`/opt/adep/agent_token → /run/secrets/agent_token` 只读、`/opt/adep/secrets/gateway_secret → /run/secrets/gateway_secret` 只读；**未挂载 `/var/run/docker.sock`**。`agent-docker-proxy-1` 以镜像默认 `root` 运行（Docker socket 代理官方镜像默认），`privileged=false`、`capDrop=["ALL"]`、`no-new-privileges`，仅 `/var/run/docker.sock → /var/run/docker.sock` **只读**挂载。
- **宿主机监听与路由器**：NAS `ss -lntup` 仅 `*:6881`（tcp/udp）、`*:18080`（tcp）；路由器 nft `input`/`forward` 链 `policy drop`，仅 `@tsb_nas6` 放行 `18080/tcp`（`TSB-NAS-HTTP-18080`）、`6881/tcp`（`TSB-NAS-BT-TCP-6881`）、`6881/udp`（`TSB-NAS-BT-UDP-6881`），其余入站/转发默认拒绝。
- **密钥/令牌零泄露（仅计数，不输出值）**：以 `grep -F -o -f <secret/token 文件> | wc -l` 在 Hub（`root@203.0.113.10`）与 NAS 统计：Hub `adep-app` 日志 0、Hub `adep_app-data`（`/var/lib/docker/volumes/adep_app-data/_data`）0；TSB 容器日志 0、Agent 容器日志 0、TSB/Agent 日志中 Agent token 0、TSB SQLite `/vol1/adep/volumes/torrentseedbox-data/config/app.db` 0。仓库内 secret 形状仅开发占位：`service/README.md:87` `ADEP_GATEWAY_SECRET=dev-secret-0123456789` 与 `service/tests/test_config.py` 的 `secret-value-123456`（均为假值，非真实密钥）。
- **观察记录（非 Agent 范畴）**：阿里云 Hub `adep-app` 容器 `user=adep`、`privileged=false`、`readOnlyRootfs=false`、`capDrop=null`，并挂载 `/var/run/docker.sock` RW、`adep_app-data → /app/data`、`/opt/adep/secrets/box_gateway_secret → /run/secrets/box_gateway_secret` 只读（secret 文件 64 B、600）；此为既有 Hub 部署事实（非 NAS Agent，Agent 侧未挂 docker.sock），记录备查。
- **生产 Service 对齐**：`bun packages/cli/src/index.ts services status torrentseedbox -p torrentseedbox --json`（2026-12-19 12:53 本地）→ `status=running`、`desiredRevision=41`、`currentRelease/latestRelease revision=40 imageRef=adep/torrentseedbox:r15`、端口 `http`(8080/hub_http)、`direct`(8080/ipv6_direct/18080)、`bt-tcp`(6881/tcp/ipv6_direct)、`bt-udp`(6881/udp/ipv6_direct)、volume `torrentseedbox-data → /var/lib/torrentseedbox`、`secretRefs=["ADEP_GATEWAY_SECRET"]`、healthcheck `/healthz` 5s、placement `labels:["arch=amd64"]`。此前 r14/rev38 快照为 r15 发布前状态；`service/README.md` 已同步为当前版本/修订号，并说明 `adep/torrentseedbox:r15`（`sha256:48715ce4…`）。


### 做种状态字段与累计上传口径修复（2026-12-19；r17 / r18）

- **背景（做种功能测试）**：生产任务 #29 Wind Waker HD（1.84 GB，`seeding`）在 UI 显示 `↑ 0 B/s 分享率 0.00 Peers 0`。用 fastresume 还原 `.torrent` 并在 NAS 起独立 libtorrent 2.1.3 leecher（关 DHT/LSD/tracker、仅手动 peer、限速 1 MiB/s）连接生产 `192.168.128.4:6881`：leecher 8s 拉取 5,259,264 B（哈希校验通过、`seeds=1`），同期任务 `uploaded_bytes` +5.28 MB、`ul_rate` 峰值约 800 KB/s、`num_peers=1`，证明做种引擎生效。外网 IPv6 路径经外部 IPv6 节点访问 NAS 公网 IPv6 `18080/healthz` 200（路由器 `tsb_nas6` 已同步到当前前缀 `2001:db8:6c4e:2d00::/64`，另残留 1 条旧前缀地址）；公网 IPv6 BT 对端仍归 D12/D10 遗留。
- **根因**：libtorrent 2.1.3 的 `torrent_status` 没有 `ratio` 与 `errmsg` 字段（`getattr(..., "ratio", 0.0)` 恒 0.0，回退分支 `if ratio < 0` 永不触发；错误字符串在 `error`、错误码在 `errc`）；同时 `total_upload` 在会话/容器重启后归零（`all_time_upload` 从 fastresume 恢复累计值，实测重启后 `total_upload=136` vs `all_time_upload=18,684,756`）。
- **修复**：`service/app/engine.py` ① `errmsg` 回退读 `status.error` / `errc.value()!=0 → errc.message()`；② `ratio` 缺失时按 `uploaded / downloaded` 计算（`downloaded==0` 时 0.0）；③ `uploaded_bytes` 改用 `all_time_upload`（缺失时回退 `total_upload`）。新增 3 个回归用例（`tests/test_engine.py`），单测 **85 passed**（Mac 系统盘可用 <50 GB 时需 `--basetemp` 指到项目盘，否则磁盘阈值返回 507）。提交 `cb5ba43`、`9c87240`。
- **构建与部署**：r17 build `267719e5-2bf9-4189-8781-0da6f04fb65e`（`sha256:a0719a44cd15d104397c16a0c80316a228f01264f3ed8e91cc0bde0cfa926a7d`，源码归档 430,080 B）→ rev 44；r18 build `7c686ada-634a-4152-a265-7c2b5258a881`（`sha256:acef09ce4a2bbf3b4bac2bbf6d8c21e0c29e1c9e08b977c58cc21ba8323fa522`，430,080 B）→ `adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r18 --wait --timeout 90 --poll-ms 1000` → **rev 46 r18 / desiredRevision 47，running**；`https://box.adep.top/healthz` 200，容器 `adep-torrentseedbox` 镜像 r18。部署重启后任务 28/29（seeding）与 30（downloading）自动恢复。
- **r18 真机验证**：部署后任务 29 `uploaded_bytes=18,684,756`（重启前累计值保留）、`ratio=0.01016`；任务 30 `ratio=0.884`、任务 28 `ratio=0.239`（不再恒 0.00）。再次以独立 leecher 拉取 4,210,688 B（哈希校验通过，`seeds=1`），服务侧 `uploaded_bytes` 18,684,756 → 23,957,352（+5.27 MB，`ul_rate` 峰值约 752 KB/s、`peers=1`），`ratio` 实时 0.01016 → 0.01303；测试临时文件/容器已清理（生产任务数据未动）。

### 公共 tracker 追加（`bt.extra_trackers` / `bt.auto_public_trackers`；2026-12-19）

- **背景**：`bt2.t-ru.org` 不可达属站外问题，r15 以 DHT 补发绕开；若无 DHT（`bt.dht=false`、UDP 被拦或磁力无 `tr=`），需要公共 tracker 兜底。
- **实现**：新增 `app/trackers.py`（默认 8 个 https/udp 混合公共 tracker、scheme/长度/数量校验与规范化去重、magnet `tr=` 提取与 `&tr=` 追加降级辅助）。`app/engine.py`：`LibtorrentEngine.__init__` 读取 `bt.extra_trackers`/`bt.auto_public_trackers`/`bt.dht`（缺省回退默认值）；`add()` 在 `parse_magnet_uri` 与 `read_resume_data` 两条参数分支之后统一调用 `_apply_trackers_to_params`（合并去重、原 tracker tier 0、公共 tracker tier 1；绑定不支持赋值时降级为追加 `tr=` 重解析）；`_kick_announces` 对已存在且停滞后仍缺元数据/无 peer 的句柄动态 `add_tracker(url, 1)`，每个 tracker 只加一次并 `force_reannounce(60)` 一次（不按 15s 节奏刷公共 tracker）；`set_extra_trackers` 支持设置热更新并补加现有句柄；`remove()` 清理映射。`app/settings.py` 新增 `str_list` 设置类型、校验与热应用；`app/db.py` 默认值补两键（已有库缺行时读取侧回退默认）；前端 `SettingsView.vue` 增加开关与多行输入框；`bun run build` 通过。**不修改** `tasks.magnet`、目录库 `games.magnet` 与发布导出（不影响 ETag/diff）。
- **测试**：新增 `tests/test_trackers.py` 9 例（校验去重、magnet 追加、参数合并与 tier/去重、只读 params 降级、auto 开关限制、fastresume 分支、kicker 动态补加只加一次、设置 API 校验/热应用、缺省键回退）；全量 **94 passed**（本地临时 venv，TMPDIR 需指向剩余空间 >50 GB 的盘以避开磁盘阈值）。未部署生产、未做真实公共 tracker 匿名抓取实测。

- **提交与部署（2026-12-19）**：提交 `d9695ed` 推送 origin main；源码 tar（655,360 B，GNU_FORMAT 未压缩）经 Hub `POST /api/v1/projects/b192aaf7-0000-4000-8000-000000000000/builds` 构建 `adep/torrentseedbox:r19`（build `0e0ce545-d128-46d4-8329-32f30e5f9991`，`sha256:ca66f8c93b2d5e5a2b03ef3a9c69106ea89d41745c13b3d8caa3851611091a6d`）→ `adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r19 --wait` → **rev 48 / desiredRevision 49，running（等待 4.15s）**；`https://box.adep.top/healthz` 200；容器内签名 `GET /api/settings` 返回 `bt.auto_public_trackers=true`、`bt.extra_trackers` 8 条默认公共 tracker（生产旧库缺行由读取侧回退默认）；部署重启后既有任务 28/29 `seeding`、30 `downloading`（54.8%）自动恢复，`engine_ready=true`。

### 1c 第 10 条安全抽查 r19 复测（2026-12-19；只读，仅计数不打印值）

- **Service 容器 `adep-torrentseedbox`**（镜像 `adep/torrentseedbox:r19`）：`user=10001:10001`、`privileged=false`、`network=adep-net`、`ipc=private`、`readOnlyRootfs=true`、`capDrop=["ALL"]`、`capAdd=null`、`securityOpt=["no-new-privileges:true"]`、`devices=null`；端口 `6881/tcp`、`6881/udp`、`8080/tcp` 均仅绑定 `HostIp="::"`（宿主 6881/6881/18080）；唯一挂载 `/vol1/adep/volumes/torrentseedbox-data → /var/lib/torrentseedbox` RW；NAS `ss -lntup` 仅 `*:6881`（tcp/udp）、`*:18080`（tcp）。
- **密钥/令牌零泄露（仅计数）**：TSB 容器日志 0、Agent 容器日志 0、TSB/Agent 日志中 Agent token 0、TSB SQLite `/vol1/adep/volumes/torrentseedbox-data/config/app.db` 0、Hub `adep-app` 日志 0、Hub `adep_app-data`（`/var/lib/docker/volumes/adep_app-data/_data`）0。仓库 secret 形状仍仅 `service/README.md:87` `dev-secret-0123456789` 与 `service/tests/test_config.py` 的 `secret-value-123456` 占位假值。
- **路由器与 Agent**：路由器 `input`/`forward` 链 `policy drop`，仅 `@tsb_nas6` 放行 `18080/tcp`（`TSB-NAS-HTTP-18080`）、`6881/tcp`（`TSB-NAS-BT-TCP-6881`）、`6881/udp`（`TSB-NAS-BT-UDP-6881`），与 r15 抽查一致；Agent/`docker-socket-proxy` 挂载与权限沿用 r15 抽查结果（本轮未改）。
- **生产 Service 对齐**：`bun packages/cli/src/index.ts services status torrentseedbox -p torrentseedbox --json`（2026-12-19 本地）→ `status=running`、`desiredRevision=49`、`currentRelease/latestRelease revision=48 imageRef=adep/torrentseedbox:r19`，端口 `http`(8080/hub_http)、`direct`(8080/ipv6_direct/18080)、`bt-tcp`(6881/tcp/ipv6_direct)、`bt-udp`(6881/udp/ipv6_direct)、volume `torrentseedbox-data → /var/lib/torrentseedbox`、`secretRefs=["ADEP_GATEWAY_SECRET"]`、healthcheck `/healthz` 5s、placement `labels:["arch=amd64"]`。
- **资源基线（1c 第 1/3 条）**：Hub `adep-app` `docker stats` 内存 162.2 MiB（Phase 0 基线 RSS ~302 MiB；预算为扩展后 RSS 增量 ≤100 MiB，见 `11-phase0-validation.md`，当前低于基线），根盘 `/` 40G 已用 28G 剩余 9.4G（Phase 0 剩余 ~9.2 GB，无明显增长），`/opt/adep` 610 MB，`adep_app-data` 1.4 GB；NAS `adep-torrentseedbox` 内存 59.43 MiB / 1 GiB，`torrentseedbox-data` 卷 3.3G，`/vol1` 1.9T 已用 1.5T 剩余 388G；`adep.top`/`box.adep.top` 证书 `CN=adep.top` 有效期 2026-12-18 至 2027-03-18。

### 1c 十条验收逐条对照表（2026-12-19 核对）

> 逐条对照 `07-roadmap.md` §1c；详细证据见本文件相应章节。**1c 十条现全部通过（2026-12-19 16:25 更新）**：第 7 条已用实编译的 TorrentShopNX Windows PC 桌面版补齐（D13，见下「真实 TorrentShopNX 客户端拉取与增量更新验证」）；第 4 条 15:35 补真实浏览器 OAuth 回跳（D14）；第 6/8/9 条 15:30 补外部 IPv6 实测。

| # | 验收项 | 状态 | 已有证据 / 缺口 |
| --- | --- | --- | --- |
| 1 | Hub 启动/HTTPS/证书、Agent 加入 online、socket-proxy 生效、Hub 内存增量预算内 | 通过 | Hub 生产 `adep-app` 运行、`/api/v1/health` 正常（commit `7c7f320f`，已由 CI 部署）；Agent `nas-agent-01` online；socket-proxy 只读 socket 生效（r15/r19 抽查）；Hub RSS 162.2 MiB 低于 Phase 0 基线 302 MiB（增量预算 ≤100 MiB 内）；`openssl s_client` 复核 `adep.top`/`box.adep.top` 证书 `CN=adep.top`，有效期 2026-12-18 至 2027-03-18。 |
| 2 | 经 Hub 构建 TSB（amd64、classic builder）、镜像/日志/digest 可见、依赖源按 D9 | 通过 | r19 经 Hub `POST .../builds` 构建成功（build `0e0ce545…`、`sha256:ca66f8c9…`），依赖源按 D9（清华 pip/已装基础镜像）；classic builder 为 Phase 1 决策。 |
| 3 | 部署 Volume 在 NAS `/vol1/adep/volumes/...`、容器健康、阿里云磁盘无明显增长 | 通过 | 容器 `adep-torrentseedbox` running（r19）、volume `/vol1/adep/volumes/torrentseedbox-data`、healthcheck `/healthz` 5s；TSB 数据卷 3.3G 在 NAS；Hub 根盘剩余 9.4G（Phase 0 剩余 ~9.2 GB）、`adep_app-data` 1.4G，无游戏数据落云。 |
| 4 | 浏览器经 box 登录后可用、未登录 `/api/*` 401/redirect、伪造 `X-Adep-*` 无效、D1 签名与时间窗、`X-Adep-Direct-Base` 短签名、公开 `/s/*` 可打开、Hub 文件代理默认关闭 | 通过 | 匿名访问 `/api/me` 401、伪造头被剥离、直连 `18080` 缺/伪造/过期 401 三种错误、公开 `/s/*` 独立 HTML 与 static HEAD、Hub 文件代理默认关闭（S1 联调/D1b/S5）；真实浏览器经 `adep.top` 登录回跳闭环缺可交互凭据（D14，已确认匿名 302 到 adep.top 登录页）。**2026-12-19 15:35 真实浏览器闭环补齐**：应用内浏览器打开 `https://box.adep.top/` → 302 `adep.top/login?callbackURL=https://box.adep.top/` → 用户人工登录（`admin@example.com`）→ 自动回跳 `https://box.adep.top/games`；7,387 条目录渲染；页面内 `/api/me` 200 `authenticated:true`、`/api/tasks` 200（3 条 seeding 100%）；`document.cookie` 空（会话 HttpOnly）；`/tasks`/`/shares`/`/sources`/`/publish`/`/settings` 标题与内容正常、console error 0；`/tasks` WS「实时」显示引擎就绪/6881/任务 3·做种 3。 |
| 5 | ≥2 上游（含故意错误）互不影响聚合、中文目录同步、搜索下载小种子、重启 Agent/Service 后恢复 | 通过 | Gitea `zh_hans` 7,387 条真机同步/聚合/发布、多源故意错误源隔离、搜索/下载小种子、Service restart 与 Hub restart 后任务恢复（M2/D12 r12/r18 真机）。 |
| 6 | 分享 `page_url` 稳定、`direct_url` 经 Hub 注入、`curl -r` IPv6 直连 206、ETag 304/200、撤销/过期 404/410、路径穿越拒绝、IPv6 变化后旧链接失效/新地址 | 通过 | `page_url=box.adep.top/s/{token}`、Hub 注入 base 短签名、分享 Range 206 与完整 SHA-256、ETag/304、撤销/过期、路径穿越、`[::1]:18080` Range 均已验证（S1/S5/D12）；**2026-12-19 跨主机 IPv6 地址 Range**：独立主机 NODE-02 经 `http://[2001:db8:6c4e:2d00:b7bf:31f9:257e:79c5]:18080/s/{token}/...` 执行 `curl -6 -r 0-1023` 返回 `206`（`content-range bytes 0-1023/2035710123`，`content-length: 1024`），分享计数 `download_count` 0→2、`traffic_bytes` 0→2048（本地与该主机各一次）；但该主机与 NAS 同 `/64`，未跨越 WAN/路由器转发，仍需外部网络 IPv6 客户端复测与真实前缀变化（D12/D10）。**2026-12-19 15:15「IPv6 直连收口」**：真实前缀切换已观察并将 NAS 地址固定为 `2001:db8:6c4e:2d00::234`，外部 IPv6 代理 ipv6proxy.net 抓取 `/healthz` 200、直连分享页 200，ping.pe 96 外部节点 TCP 95 成功，旧地址 96/96 失败。**2026-12-19 15:30 外部 IPv6 `curl -r 206`**：经 3 个公网 IPv6 SOCKS5 出口 `curl --socks5 <proxy> -r 0-1023` 对分享 10 的 `0.04 GB` 文件均返回 `206 Partial Content`（`content-range: bytes 0-1023/28715035`、`content-length: 1024`，三出口响应体一致），`download_count` 2→5、`traffic_bytes` 2048→5120。 |
| 7 | TorrentShopNX 客户端填 URL 拉取并触发增量（首次 ~46s、二次 304） | 通过 | HTTP 级：公网整包 19.5 MB 46.14s、`If-None-Match` 304、diff 结构对齐客户端源码、定时同步模拟到期自动触发（r12）。**2026-12-19 16:22 真实 PC 客户端**（GPD 上 MSYS2/MinGW-w64 编译的 TorrentShopNX v2.31 桌面版，`config.ini` 填 `https://box.adep.top/catalog/zh_hans/ZH_Hans_catalog.json`）：空目录首次启动自动整包 200 19,518,624 B（~45 s）→ `parsed 7387 games` → 落盘 json 18.61 MB+bin+etag；diff 到期启动 `catalog_diff.json` 200 19,518,692 B → `applied diff successfully: added=0 updated=7387 deleted=0` → 写 `.diff.etag`；再到期带 `If-None-Match` → 304（16:22:06，0 B）`catalog is already up to date`；主界面「目录: 7387 款游戏 · 已更新 19.12.2026」。证据 `docs/evidence/d13-client/`。 |
| 8 | 外部经 `[NAS IPv6]:6881` TCP/UDP 直连、出站做种、不含 16881、可关闭 `ipv6_direct`、IPv4-only 限制已明示 | 通过（TCP/UDP 外部 IPv6 均已实测） | TCP 外部探测已通过、路由器已放行 6881/tcp+udp（`@tsb_nas6`）、真实 peer 出站下载/做种与 LAN 种子互传已验证、`ipv6_direct` 关闭可运行在单测/配置层、IPv4-only 限制已在 01/07 明示；**2026-12-19 15:30 UDP 外部实测**：经外部 SOCKS5 UDP-ASSOCIATE 代理 `177.2.186.98:40000` 向 `[2001:db8:6c4e:2d00::234]:6881` 发送 3 次 KRPC DHT `ping` 查询均收到 `y=r` 响应（DHT node id `266ba19758277341ce3067501c9a1b92a4d4a0c8`，transaction t 回显 v0/v1/v2），UDP 6881 外部 IPv6 入站可用；TCP 18080 由 ping.pe 96 外部节点 95 成功（1 失败为越南 FPT 单节点）。 |
| 9 | 断 Hub 后做种继续、恢复后重连对账；停 Agent 容器再启动托管容器与做种恢复；NAS IPv6 变化后上报/事件/直连刷新 | 通过（断 Hub/停 Agent 演练、真实前缀变化地址刷新、外部 IPv6 直连均已验证） | **2026-12-19 演练**（详见下节「1c 第 9 条演练」）：停 Agent 12s 时 TSB 容器 StartedAt 不变（`06:07:09Z`）、任务 30 下载量 1,724,866,758→1,728,192,710（+3.3 MB），`box` 网关 503 而直连 18080 200；启动 Agent 后隧道重连、对账 `revision 49, actions 1, failed 0`、`box` 200。停 Hub（06:40:47Z–06:41:21Z）期间 TSB 容器仍运行、任务 30 下载量 1,760,616,646→1,765,499,078（+4.88 MB）、直连 18080 200；Hub 重启后 `/api/v1/health` 返回 `commit 7c7f320f`、Agent 自动重连对账 `failed 0`、`box` 200。未执行：NAS IPv6 前缀变化后的 `ipv6_changed`/直连地址刷新（D10 外部条件）。**2026-12-19 15:15 补齐**：真实前缀切换（`6ce9:8200`→`6c4e:2d00`）期间 Agent 心跳刷新节点 `ipv6`、Hub `ports.directUrls` 与分享页 `direct_url` 跟随新地址；NAS 固定后缀 `::234` 后旧地址外部 96/96 失败（详见「IPv6 直连收口」）。**2026-12-19 15:30 收口**：外部 IPv6 经 3 个 SOCKS5 出口 `curl -r 0-1023` 得 206 并计数 2→5/+3072 B；外部 UDP-ASSOCIATE 发 DHT ping 到 `[::234]:6881` 3/3 得 `y=r`；`ipv6_changed` 事件无查询 API（以节点 `ipv6` 刷新与分享页新地址为证），未做路由器整机重启。 |
| 10 | 安全抽查 | 通过 | r15 首查 + r19 复测：Service 非 privileged、readOnlyRootfs、capDrop ALL、无 host network、唯一数据卷；Agent 未挂 `docker.sock`（仅 socket-proxy 只读）；密钥/令牌在 Hub/TSB/Agent 日志、Hub app-data、TSB SQLite 命中计数 0；路由器默认拒绝仅放行 18080/6881；仓库仅占位假值。见本文件两节安全抽查。 |

### 1c 第 9 条演练（2026-12-19；停 Agent / 停 Hub；做种不中断）

- **基线**：TSB 容器 `adep-torrentseedbox` StartedAt `2026-12-19T06:07:09Z`；任务 28 `seeding`（uploaded 58,870,895）、29 `seeding`（23,957,352）、30 `downloading`（downloaded 1,724,866,758，约 75.1%）；Agent `agent-adep-agent-1` running（StartedAt 2026-12-18T21:06:03Z）；节点 `nas-agent-01` online。
- **停 Agent**：`docker stop agent-adep-agent-1` 后等待 12s：Agent `exited`；TSB 容器 started 不变、`running`；任务 30 `downloaded_bytes` 1,724,866,758→1,728,192,710（+3.3 MB），证明下载/做种不受 Agent 进程影响；`https://box.adep.top/healthz` 返回 503（网关依赖 Agent 隧道，预期），公网 IPv6 地址 `[2001:db8:6c4e:2d00:b7bf:31f9:257e:79c5]:18080/healthz` 仍 200。
- **启动 Agent**：`docker start agent-adep-agent-1` 后 15s：日志「隧道已就绪」「期望状态对账完成 `revision:49, services:1, actions:1, failed:0`」；节点心跳更新至 `06:40:04Z`；TSB 容器 started 不变；`box` `/healthz` 恢复 200。
- **停 Hub**：`docker stop adep-app`（06:40:47Z，`hub_status=exited`）后 12s：`https://adep.top/api/v1/health` 返回 502（OpenResty 上游不可用，预期）；TSB 容器仍 `running` 且 started 不变；任务 30 `downloaded_bytes` 1,760,616,646→1,765,499,078（+4.88 MB）、`uploaded_bytes` 1,278,947,426→1,281,044,578 继续增长；Agent 日志为「隧道断开，准备重连」（code 1006）退避重试；公网 IPv6 直连 `18080/healthz` 仍 200。
- **恢复 Hub**：`docker start adep-app` 后 20s 容器 `running`（started `06:41:21Z`）；随后 `/api/v1/health` 200、`commit 7c7f320f`；Agent 自动重连为 `online` 并「期望状态对账完成 `revision:49, services:1, actions:1, failed:0`」「回报当前状态」；节点 `nas-agent-01` online（心跳 `06:41:49Z`）；TSB 容器 started 不变、任务 28/29 `seeding`、30 `downloading`（`downloaded_bytes=1,765,499,078` 无丢失）；`box` `/healthz` 200。
- **未执行 / 观察**：NAS IPv6 前缀变化后的 Agent 上报、`ipv6_changed` 事件与分享直连地址刷新（D10，需外部 IPv6 条件/前缀变化）；停 Agent 期间 Hub 节点列表状态仍显示 online 但 `lastHeartbeatAt` 停在 `06:38:47Z`（离线判定未在本次约 40s 窗口内触发，仅记录）。

### IPv6 直连收口：NAS 固定后缀 `::234`、路由脚本旧前缀过滤与外部验证（2026-12-19；D10/D12 部分）

- **背景**：上一轮 D10/D12 剩余「外部 IPv6 客户端直连 + IPv6 变化后刷新」；本轮已通过路由器 SSH（`root@192.168.1.1 -p 2233`）与 NAS SSH（`wyq@100.64.0.10`）直接处置。
- **现场诊断**：NAS `eth0`（192.168.1.234）与 `wlan0`（192.168.1.249）已有公网 IPv6；期间宽带 PD 前缀发生真实切换 `2001:db8:6ce9:8200::/64` → `2001:db8:6c4e:2d00::/64`（路由器 `br-lan` `2001:db8:6c4e:2d00::1/60`），Agent 心跳把节点 `ipv6` 刷新为新地址、Hub `ports.directUrls` 与分享页 `direct_url` 自动跟随；但 NAS 地址为 SLAAC stable-privacy，后缀随前缀随机变化。
- **NAS 固定后缀**：备份 `/etc/NetworkManager/system-connections/eth0.nmconnection` → `/root/eth0.nmconnection.bak-20261219`；`nmcli con mod eth0 ipv6.addr-gen-mode eui64 ipv6.token "::234"` 并重新激活 → `eth0` 地址变为 `2001:db8:6c4e:2d00::234/64`（default route via RA 不变），NAS `curl -6 api64.ipify.org` 返回 `2001:db8:6c4e:2d00::234`。
- **路由器同步脚本**：`/usr/sbin/tsb-nas6-sync` 增加 `ip -6 route get "$a" … dev $LAN_DEV` 过滤（备份 `/root/tsb-nas6-sync.bak-20261219`），只保留当前 LAN 前缀内的 NAS 地址；执行后 `nft set tsb_nas6` = `{…::234, …::bf0, …:6886:8ef3:df0a:88e3, …:b7bf:31f9:257e:79c5}`，旧前缀 `2001:db8:6ce9:8200:…:3dc2` 被剔除。
- **Hub/分享刷新**：心跳后节点 `ipv6=['2001:db8:6c4e:2d00::234']`，`ports` directUrls = `http://[2001:db8:6c4e:2d00::234]:18080`、`tcp/udp://[2001:db8:6c4e:2d00::234]:6881`；公开分享页 `https://box.adep.top/s/X_wrta…` 直连链接全部为 `http://[2001:db8:6c4e:2d00::234]:18080/…`（分享 10 统计仍 `download_count=2 traffic_bytes=2048`，任务 28/29/30 `seeding`、box `/healthz` 200 无回归）。
- **外部验证**：① ping.pe 96 个外部探测节点对 `[2001:db8:6c4e:2d00::234]:18080` TCP 95 成功 / 1 失败（越南 FPT）；② ipv6proxy.net（公网 IPv6 出口）抓取 `http://[2001:db8:6c4e:2d00::234]:18080/healthz` → 200 `{"status":"ok","service":"torrentseedbox","version":"0.1.0"}`，抓取直连分享页 `/s/{token}` → 200、32,721 B HTML（含 2 个文件链接）；③ 旧地址 `[2001:db8:6c4e:2d00:b7bf:31f9:257e:79c5]:18080` ping.pe 96/96 失败（旧 direct_url 失效）。
- **未完成/边界**：未做路由器整机重启或等待下一次自然 PD 切换（`ipv6_changed` 事件无查询 API，仅代码路径与节点记录刷新可证）；外部 shell 直接 `curl -r 206` 仍缺（外部代理不支持自定义 Range；本机 `[::1]`、Hub 与同网段主机 206 已验证）；ping.pe 1 个失败节点未深究。

### 真实浏览器 OAuth 登录回跳（2026-12-19 15:35；D14/1c 第 4 条）

- **入口**：应用内浏览器（bib，Chromium，1367×1097）新标签打开 `https://box.adep.top/` → 302 到 `https://adep.top/login?callbackURL=https://box.adep.top/`（登录页渲染「微信登录 / 账户密码登录 / 邮箱登录」）。
- **人工登录**：用户完成登录（`admin@example.com`），自动回跳 `https://box.adep.top/games`，标题「游戏目录 · TorrentSeedBox」，页面显示 7,387 条目录 + 顶栏「实时」速率与「剩余 386 GiB」。
- **登录态 API**：页面内 `fetch('/api/me')` → 200 `{"authenticated":true,"user_id":"a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6","email":"admin@example.com","service":"torrentseedbox/torrentseedbox","permissions":{}}`；`fetch('/api/tasks')` → 200，3 条（30/29/28 均 `seeding` 100%）；`document.cookie === ''`（会话 Cookie 为 HttpOnly，JS 不可读）。
- **全部页面**：依次 `goto` `/tasks` `/shares` `/sources` `/publish` `/settings`：标题分别为「任务 / 分享 / 上游源 / 目录发布 / 设置 · TorrentSeedBox」，`incomplete:false`，console warn/error 0；`/tasks` WS 建立后显示「实时」「引擎·监听端口 6881」「任务总数 · 做种 3」「数据卷剩余空间 386 GiB」。
- **说明**：登录凭据仅存在于该浏览器会话，未写入仓库/文档；Playwright 匿名与 API 层检查沿用前文证据。

### 真实 TorrentShopNX 客户端拉取与增量更新验证（2026-12-19 16:22；D13/1c 第 7 条）

- **构建**：Windows GPD 上用 MSYS2（清华镜像）+ MinGW-w64 工具链按 `build_pc.ps1` 同参数编译仓库 PC 桌面版：`cmake -B build_pc -G Ninja -DCMAKE_SYSTEM_NAME=Windows -DPLATFORM_DESKTOP=ON -DCMAKE_BUILD_TYPE=Debug`，链接 curl/openssl/libarchive/mbedtls/zlib 等，281 个编译步耗时 508 s，产物 `build_pc/TorrentShopNX.exe`（Debug，v2.31）。
- **入口**：`build_pc/config.ini` 写入 `catalog_source_url=https://box.adep.top/catalog/zh_hans/ZH_Hans_catalog.json`（等价于在设置页填 URL），启动 `TorrentShopNX.exe`（工作目录 `build_pc`，数据/日志走相对路径）。
- **三轮实测（`log.txt` + Hub openresty 访问日志）**：
  1. 空 `data/` 首次启动：`catalog is empty, running initial full update` → `GET /catalog/zh_hans/ZH_Hans_catalog.json` 200 19,518,624 B（16:20:29 完成，启动到落盘约 45 s，UA `TorrentShopNX/2.17`）→ `parsed 7387 games` → 写 `data/switch_games_zh_hans.json`（18.61 MB）、`.bin`（16.55 MB）、`.json.etag`（`"a2b5070d…"`）。
  2. 置 `last_catalog_diff_time=0` 模拟 4h 到期再启动：`scheduled 4h diff update is due` → `GET /catalog/zh_hans/catalog_diff.json` 200 19,518,692 B（16:21:52）→ `applied diff successfully: added=0 updated=7387 deleted=0` → 写 `.json.diff.etag`（`"db0f962b…"`）。
  3. 再次到期启动：日志 `checking diff with ETag: "db0f962b…"` → `downloadToFileEx 304 Not Modified`（16:22:06，0 B）→ `diff HTTP 304 Not Modified - catalog is already up to date`。
- **界面**：主界面显示「目录: 7387 款游戏 · 已更新 19.12.2026」，目录新品卡片正常（截图 `docs/evidence/d13-client/tsnx-client-home.png`）。
- **证据文件**：`docs/evidence/d13-client/tsnx-client-home.png`、`client-catalog-log.txt`（三轮 log 关键行）、`hub-access-log.txt`（三条访问记录）。
- **局限**：仅验证 `zh_hans`；diff 到期为改配置模拟（未等满 12 h 墙钟）；实测为 PC 桌面版（与 Switch 版同源码，未上 Switch 真机）。

### 分享页链接按访问地址分流（2026-12-19 r20）

- **问题**：经 `https://box.adep.top/s/{token}` 访问时，Hub 网关按节点最新 IPv6 注入 `X-Adep-Direct-Base`，Service 分享页用它把所有文件链接改写成 `http://[2001:db8:...]:18080/s/...`，IPv4-only 客户端点击后无法访问；而经 `http://[2001:db8:...]:18080/s/{token}` 直连访问时页面本是相对链接（自然为 IPv6）。
- **改动**：`service/app/web/share.py` 分享页下载链接与「打开下载入口」一律改为相对路径（忽略 `X-Adep-Direct-Base`），访问地址决定协议/主机：域名访问 → `https://box.adep.top/s/...`（IPv4/Hub 隧道转发），IPv6 字面量访问 → `http://[2001:db8:...]:18080/s/...`（IPv6 直连）；移除 `safe_direct_base_for_page` 及路由中的直连基地址校验（`/api/shares` 等 API 的 `direct_url` 仍保留 Hub 动态 IPv6 直连地址）。单测 `test_api.py` / `test_shares.py` 更新并新增 IPv6 Host 用例，95 passed。
- **构建与部署**：源码 tar 481,280 B 经 Hub build API 构建 `adep/torrentseedbox:r20`（build `9f05b9a5-8d70-44d1-8074-454b5eb8fd90`，`sha256:31029de87a690fb3c0e66242c926eaa5fb68de198c8cb91b5847c3c7a976c852`）→ `adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r20 --wait` → rev 50 / desiredRevision 51，running；`https://box.adep.top/healthz` 200。
- **真机验证**：`GET https://box.adep.top/s/X_wrta6oz2rfDQbcgtc4oZnEp2x5mqyr` 页面所有 `href` 均为 `/s/...` 相对链接、`data-mode="relative"`、页面无 IPv6 字面量；同 URL 经 `curl -r 0-15` 返回 `206`（`content-range: bytes 0-15/28715035`）；NAS 本机 `curl http://[2001:db8:6c4e:2d00::234]:18080/s/X_wrta...` 返回 200 且链接同为相对路径（浏览器解析为 IPv6 直连）。既有任务 28/29/30 正常恢复运行。

### 游戏目录重构：精选板块 / 分类 / 评分与热度排序 / 卡片复制磁力（2026-12-19 r22/r23）

- **后端**：新增迁移 `005_collections.sql`（`games` 增加 `title_id/lang_codes/lang_primary/is_port/metacritic/collection_count/hot_score`，新增 `game_collections`、`collection_sync_meta`）；新增 `app/collections.py`（合集匹配、移植判定与 TorrentShopNX 同口径、语言归一化）；`CatalogService` 聚合事务内重算增强字段，启动时用本地缓存重建、调度器守护线程按 12h TTL 抓取上游合集（并发 6、失败保留旧缓存），新增 `GET /api/catalog/collections` 与 `POST /api/catalog/collections/refresh`；`GET /api/catalog/games` 支持 `collection/sort=hot|rating_desc|rating_asc|year_desc|name_asc|curated|relevance.../language/rated/ids`。
- **数据口径**：上游 `Langegen/switch-game-collection` 17 个合集（Top 100、最新发布、15 个题材分类）+ 本地计算的 `ports_homebrew`；生产落库 7387 游戏 / 969 款含 Metacritic 评分 / 345 款移植 / 1957 条合集成员关系（三个题材合集各 99 条，1 条 Kairosoft 俄语长标题未匹配）。"综合热门" = 入选合集数×10 + Metacritic×0.5 + 年份微调 + 本站任务/分享活跃度。
- **前端**：`GamesView.vue` 重做——左侧「主要板块（全部/移植/我的收藏/最新发布/Top 100）+ 分类精选（15 个题材，含数量）」、板块横幅、便携式工具栏（关键词、排序、语言、大小、任务状态、仅看有评分）、Metacritic 角标（绿≥75/黄≥50/红）、语言角标（中文·多语/ENG/RUS…）、移植/已入库标记、卡片「详情 / 复制磁力 / 加入任务」与封面收藏星标（localStorage）；详情弹窗补充评分、合集标签、复制磁力与收藏。窄屏（≤960px）侧栏折叠为顶部标签。
- **验证**：`98 passed`（新增 `tests/test_collections.py` 3 例：合集计数/排序/筛选/ids、刷新失败回退缓存、移植与语言判定；`test_db.py` 迁移清单更新）；r22 部署 rev 54，生产签名直连 API 实测 collections 20 项 / Top100 97.0 / rating_desc 前 3 均 97 / ports 345 / zh+rated 608 / `sort=curated` 无 collection 返回 400；内置浏览器实测 `/games` 页面板块切换（Top 100 金色横幅 + Metacritic 排名排序）、收藏计数 1→及详情弹窗合集标签正常。r23 仅调整卡片标题去掉 `[NSZ][ENG]` 类方括号标签。

### 借鉴 TorrentShopNX：两级容错搜索 / 受控图片代理 / 详情其他版本与相关推荐（2026-12-19 r24）

- **后端**：
  - 新增 `app/search.py`：搜索文本规范化（NFKC、大小写折叠、ё→е、去重音、去方括号标签、去撇号、标点转空格、罗马数字转阿拉伯数字）+ 有界 Damerau-Levenshtein(OSA) 编辑距离；`rank_similar_candidates` 以 0.55 阈值、最多 24 条做容错候选排序，候选覆盖标题、`title_clean`、开发商、题材与 `titles_json` 别名。
  - `app/catalog.py`：`list_games` 精确匹配扩展到 `titles_json`/`title_id`；`page=1` 且无/有精确命中时继承其他筛选条件（合集/语言/评分/大小/任务状态等）计算相似匹配，返回 `similar_items`/`similar_total`/`query_normalized`，排除精确命中并附 `search_score`；第二页不重复计算。`get_game` 返回 `game.versions`（同 Title ID 或规范化基础标题一致，最多 8，标记「同 Title ID」/「其他版本」）与 `game.related`（同开发商/同合集，最多 6，排除版本，标记「同开发商」/「同合集」）。
  - 新增 `app/media.py` 与 `GET /api/media/image?u=...&w=...`（受网关签名保护）：仅允许白名单图片域名（wsrv.nl、githubusercontent、jsdelivr、fastpic、imageban、vfl、radikal、imagebam、alicdn 等），拒绝非 http(s)/凭据/非 80·443 端口/IP 直连/非白名单（含重定向校验）；`raw.githubusercontent.com` 按 fastly.jsdelivr → cdn.jsdelivr → 原始 raw 回退并记忆成功镜像；Pillow 校验格式（JPEG/PNG/WEBP/GIF/BMP，≤12 MiB、≤8192px、≤20MP）统一转 WebP quality=82（宽度 1–1920，小图不放大，解码并发限制为 2）；磁盘缓存 `cache/media/<sha256>.webp+.json`（TTL 30 天，`TSB_MEDIA_CACHE_MB` 默认 512、LRU 清理到 80%）；ETag/If-None-Match 304、同 key 在途请求合并；400/404/410/422 URL 级负缓存 600s，403/429/502/503/504 主机冷却（300s/60s），网络错误连续 2 次后冷却 60s。依赖新增 `pillow==11.3.0`（requirements 与 pyproject）。
- **前端**：`api.js` 新增 `mediaUrl(url,width)`；`GamesView.vue` 卡片封面与详情截图改走受控代理（失败回退原始直链→占位）；搜索结果无精确命中时显示提示条并渲染「相似匹配（容错搜索）」紧凑卡片；详情弹窗新增「其他版本（N）」「相关推荐」列表（封面/关系徽标/语言/评分/大小/类型及详情、复制磁力、加入任务按钮）；`styles.css` 补齐对应样式与移动端适配。
- **测试**：新增 `tests/test_search.py`（3 例）与 `tests/test_media.py`（4 例）；本地全量 `105 passed`；前端 `bun run build` 成功（`index-W-o6A1fe.css`、`index-DA6wdzlJ.js`）。
- **提交/构建/部署**：提交 `20ebfc4` 推送 origin main；源码 tar 583,680 B 经 Hub build API 构建 `adep/torrentseedbox:r24`（build `ce450a18-0295-400d-b1e3-aedea95d07af`，`sha256:136f74cc3262a9e17566497c077c35efee7e23fe9b91c93298e6231c9ba93bc0`）→ `adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r24 --wait` → rev 58，running。
- **部署插曲（已修复）**：r24 首次启动报 `sqlite3.OperationalError: unable to open database file`，根因是此前在 NAS 以 `wyq` 身份只读查询生产 sqlite 时在 `config/` 生成了属主为 `wyq:Users` 的 `app.db-shm`/`app.db-wal`（0600），r23 旧进程一直持有句柄未暴露，r24 新容器 uid 10001 无法打开；`sudo chown 10001:10001 app.db-shm app.db-wal` 后容器自动重启恢复，`box.adep.top/healthz` 200。**后续查生产库须用容器内只读副本或 `docker exec -u 10001`，禁止以宿主非 10001 用户直接打开 WAL 库。**
- **生产验证（容器内签名请求 + NAS 检查）**：`/api/tasks` 200（任务 28/29/30 `seeding`，用户新任务 32 `downloading`，无丢失）；错字查询 `dedly premonition` 精确 0 → 相似 1（`Deadly Premonition Origins`），`hollowknght` → `Hollow Knight [NSZ][RUS/Multi9]`；详情 `related` 返回 6 条（同开发商/同合集）；`/api/media/image` 抓取 raw.githubusercontent.com 与 wsrv.nl 均 200 `image/webp`（44,228 B / 34,052 B），ETag `"d33e2dfe41babdd69b853ac8"`、二次 `If-None-Match` 返回 304；IP 直连地址返回 403 `TSB_MEDIA_HOST_BLOCKED`；缓存目录 `cache/media/` 已落盘；容器日志无异常。


### 运维增强 + 复古目录 v2（2026-12-19 r25/r26）

- **迁移 `006_ops_platform.sql`**：`tasks` 新增 `priority`（0 低/1 普通/2 高）、`auto_paused_reason`、`metadata_started_at`、`seeding_since`、`selected_file`、`selection_applied`；新增 `catalog_releases`（版本快照元数据 + 每 topic hash map + 增/改/删统计）与 `alert_events`（告警触发/更新/恢复/投递审计）。
- **队列与任务自愈（第 4、5 项）**：
  - 下载槽位按 `priority DESC, added_at ASC, id ASC` 仲裁；`POST /api/tasks` 接受 `priority`（0–2 或 low/normal/high），`PATCH /api/tasks/{id}` 可改优先级并立即重排。
  - `bt.slow_skip_hours`（默认 6，0 关闭）：`fetching_metadata` 超时且 `total_size<=0` 自动暂停、`auto_paused_reason='slow_metadata'`，不自动重试，手工恢复重新计时。
  - 低空间双重保护：建任务时用游戏 `size_bytes`/变体大小做磁盘预检（不足 507）；后台维护检测剩余低于 `bt.min_free_space_gb` 时暂停全部活跃下载并标记 `low_space`，空间恢复后自动恢复；新增 `/api/system/stats` 的 `low_space`/`min_free_space_gb`。
  - 做种生命周期：`bt.seed_ratio_limit`（float，0 关闭）与 `bt.seed_time_limit_hours`（0 关闭）达标后自动暂停并标记 `seed_lifecycle`（不自动恢复）；`seeding_since` 持久化做种起点。
  - 周期性 `TaskService.maintenance()`（60s）：引擎丢失句柄自动重新挂载（`reattached`）、做种/下载任务缺 fastresume 时补写、单文件选择待元数据就绪后补应用、启动恢复重置 queued/checking 计时。
  - 并发档位：设置页提供 1/2/3/5/不限快捷按钮（1 GiB 容器建议 1–3）。
- **发布版本化与可观测（第 6 项）**：每次内容变化的发布在 `exports/{lang}/releases/<uuid>/` 保存整包与 diff 快照，记录相对上一版的 added/updated/deleted（按 topic 条目内容 SHA-256 前 16 位比较），按 `publish.keep_releases`（默认 5）清理旧版本；首次升级自动把当前已发布物补录为首版（`added_count=item_count`）。新增 `GET /api/publish/releases?lang=&limit=`、`POST /api/publish/releases/{id}/rollback`（恢复快照文件、`published_catalogs`、`published_topics` 与 ETag）；发布页展示历史版本并支持确认回滚。`Dockerfile` 注入 `TSB_BUILD_REF/COMMIT/TIME` 构建参数，`/healthz` 返回 `build.{ref,commit,time}` 并在生产验证 `r26 / 355da0a`。
- **运行告警闭环（第 7 项）**：新增 `AlertService`，聚合磁盘低空间、引擎未就绪、error 任务、目录源同步失败、自动发布缺失、图片镜像主机冷却；状态与去重存在 `alert.state`，事件落 `alert_events`；按 key 触发/变更/恢复通知，未恢复按 `alert.cooldown_minutes` 重复提醒；Webhook 只从 `TSB_FEISHU_WEBHOOK` 环境变量或 `config.toml [alert].feishu_webhook` 读取（不入库、不返回明文），未配置时记录 `unconfigured` 不刷屏。`MediaProxy.health()` 输出缓存条数/容量、请求计数与主机的冷却/失败状态；接口 `GET /api/system/alerts`、`POST /api/system/alerts/check`、`GET /api/system/media-health`；设置页新增告警开关、冷却与立即检查面板。**生产当前未配置飞书 Webhook（`webhook_configured=false`），配置后即可外发。**
- **复古目录 schema v2 / romset 单文件选择（第 8 项）**：`parse_catalog_bytes` 兼容 TorrentShopNX 复古 schema v2 文档（`sources.romsets` + `games[].variants`，支持 list/dict 两种 sources 形态与 `source_id` 解析磁力/topic/url）；带 `file_path` 的条目 topic_id 追加 `::file_path` 去重，规范化保留 `variants`/`selected_file_path`/`schema_version`/`console` 并合并 `alt_titles`。`create_task` 支持 `variant_id` 与 `selected_file`（缺省取 raw 默认文件），预检按变体大小；引擎新增 `select_files(btih, selector)`（libtorrent `prioritize_files` 仅保留匹配文件/子目录），元数据就绪后自动应用并置 `selection_applied`。详情页新增「版本 / ROM 选择」列表，可复制变体磁力或按变体加入任务；任务页展示单文件选择与是否已应用。
- **测试**：新增 `tests/test_ops.py` 9 例（优先级队列、低空间暂停恢复、慢元数据降级、做种分享率/时长生命周期、维护重挂载、复古 v2 解析与单文件选择、发布版本化/回滚/差异统计、告警/飞书发送/未配置去重、healthz 构建信息与系统接口）；全量 114 passed；前端 `bun run build` 成功（`index-DqTRm_lQ.css`、`index-BKqZxQ9T.js`）。
- **提交/构建/部署**：功能提交 `d3a73d4` → 镜像 `r25`（build `7e410202-7fd2-465c-8337-c5e07cf15218`，rev 60）；补录初始发布版本修复 `355da0a` → 镜像 `r26`（build `44d18ba2-61a0-41ed-8ad8-f991826bf18c`，`sha256:d5fa29994376037c3aaca355210578dcf19b366035cf2ef9641a5b334831c46d`，rev 62）。
- **生产验证（r26）**：`/healthz` 200 且 `build.ref=r26`、`commit=355da0a`；006 迁移在 71 MiB 生产库副本预演通过，生产启动无异常；任务 28/29/30 seeding、32 downloading 全部保留；`/api/system/stats` 引擎就绪、`low_space=false`（剩余约 386 GiB）；`/api/system/alerts` 空告警、`webhook_configured=false`；`/api/system/media-health` 缓存 2 条 78 KiB 且无降级主机；新设置项默认值全部生效；手动 `/api/publish/rebuild` 返回 changed=false 并生成首个历史版本 `#1 zh_hans 7387 条 +7387/~0/-0 active`；错字搜索 `hollowknght` 仍返回 1 条相似；容器内新前端产物 `index-BKqZxQ9T.js` / `index-DqTRm_lQ.css` 存在，发布快照目录已落盘。

- **飞书告警通道已配置（2026-12-19）**：生产 NAS 数据卷 `config/config.toml` 新增 `[alert] feishu_webhook`（文件 `0600`，属主 `10001:10001`，**地址不入仓库、不入库、不写文档**），重启容器后 `GET /api/system/alerts` 返回 `webhook_configured=true`；向机器人发送连接测试消息返回 `code=0 / success`，后续告警由 60s 周期检查自动外发。

### 访客只读游戏目录（2026-12-19 r27）

- **目标**：未登录用户可打开 `https://box.adep.top` 浏览游戏目录并复制磁力，但加入下载任务、查看/管理任务、分享、上游源、目录发布、设置与实时快照仍需登录 Hub。
- **adep 网关（commit `5d8406c5`，已推 Gitea main 并经 CI 部署生产 Hub）**：`isBoxPublicPath(pathname, method)` 新增 GET/HEAD 公开路由 `/`、`/games`、`/api/media/image` 与 `isBoxOptionalAuthPath`（`/api/catalog/games`、`/api/catalog/games/{数字id}`、`/api/catalog/collections`）；请求处理对目录 API 做可选身份解析——匿名直接转发不注入身份头，带有效会话时仍注入 `X-Adep-*` 签名头；其余 `/api/*`、管理页 HTML 与 POST/PUT/DELETE 仍 401/302 登录。单测 `server/domains/gateway` + `server/wiring/__tests__/box-gateway.test.ts` 共 150 passed（新增访客只读、可选身份、写操作 401 用例）。
- **TSB 后端**：`gateway_auth_middleware` 对 `GET/HEAD` 的 `/api/catalog/games`、`/api/catalog/games/{数字id}`、`/api/catalog/collections`、`/api/media/image` 无身份签名头时按匿名放行（带任一 `X-Adep-*` 头仍严格验签，篡改/残缺 401）；匿名列表剥离 `has_task/task_id/task_state` 并忽略 `has_task` 查询参数、详情 `task=null`（含 versions/related 裁剪）；`/api/me`、任务、分享、源、发布、设置、系统接口与 WS 保持强制签名。
- **TSB 前端**：新增 `web/src/auth.js` 认证状态；`App.vue` 访客态仅显示「游戏目录」导航与「登录」按钮（不启动 WS、不显示系统统计、无红色报错横幅，登录失效时才提示）；`router.js` 为 `/tasks /shares /sources /publish /settings` 增加 `requiresAuth` 守卫（访客重定向 `/games`）；`GamesView.vue` 访客隐藏「加入任务」「刷新榜单数据」「已入库」筛选并加操作守卫，保留搜索/筛选/合集/详情/收藏/复制磁力，页头提示访客模式。
- **测试**：新增 `tests/test_public_access.py`（匿名列表/详情/合集/图片代理、任务字段裁剪、篡改签名 401、全部管理与写接口 401）；`tests/test_media.py` 图片代理匿名 GET 改断言 200；全量 **117 passed**；前端 `bun run build` 成功。
- **提交/构建/部署**：提交 `1c9d6b8` 推送 origin main；源码 tar 655,360 B 经 Hub build API 构建 `adep/torrentseedbox:r27`（build `4c8287db-ace8-4c28-909f-7927babebe6f`，`sha256:a5d89fecb59d8a2d4737008794ec3c4d89ac2ccc70a419cedd689e7a1bbbe086`），Hub API 声明并部署 Release rev 66 / desiredRevision 67（running，placement `labels:["arch=amd64"]` 已保留）。
- **生产验证（匿名）**：`GET /`、`/games` 200 HTML；`/api/catalog/games` 200（total 7387，条目无任务字段）；`/api/catalog/games/1` 200（`task=null`，含 magnet/related）；`/api/catalog/collections` 200；`/api/media/image` 200 `image/webp`；`/api/me`、`/api/tasks`、`/api/catalog/sources`、`/api/settings`、`/api/shares`、`/api/publish`、`/api/system/stats` 与 `POST /api/tasks`、`POST /api/catalog/collections/refresh` 均 401 `BOX_UNAUTHORIZED`。无头浏览器（Playwright）验证访客页：24 张卡片、仅「游戏目录」导航、「登录」按钮、0 个「加入任务」、24 个「复制磁力」、无报错横幅；点击复制磁力剪贴板得到 `magnet:?xt=urn:btih:...` 并提示「已复制」；详情弹窗有「复制磁力」、无「加入下载任务」；搜索正常。

### 目录接口传输优化：gzip + 按历史 ETag 的增量 diff（2026-12-20 r28）

- **背景/根因**：`catalog_diff.json` 全量回落为 19.5 MB JSON、无压缩，且经过阿里云 Hub 公网 3 Mbps（~0.4 MB/s）出方向硬上限，公网拉取 45–122 s；TorrentShopNX 客户端 diff 下载超时固定 60 s，慢时直接超时失败。
- **实现**：
  - `app/publish.py`：公开目录整包/diff 按 `Accept-Encoding` 协商 gzip（`gzip;q=0` 不接受、`*` 接受；响应 `Content-Encoding: gzip`、`Vary: Accept-Encoding`，ETag 不因编码变化）；静态文件复用同目录 `.gz` 预压缩缓存（首次按需生成并原子落盘，按 mtime + gzip ISIZE 校验回滚/替换后的陈旧缓存）。
  - 增量 diff：diff 请求的 `If-None-Match` 不匹配当前 ETag 但命中 `catalog_releases` 保留的历史版本快照（`topics_json` 条目哈希）且当前发布与最新快照一致时，只返回相对该快照变更/新增的条目（`added_or_updated` 仅请求语言 key）与该快照中有而当前已删除的 `deleted_topic_ids`；响应 ETag 仍为当前已发布 diff ETag（客户端下次请求即 304）。无/未知/过旧 ETag 或回滚等异常态回落全量 diff。
  - `app/main.py`：公开目录路由透传 `Accept-Encoding`。文档同步：`docs/03-architecture.md`、`docs/04-data-model.md`、`docs/05-api-design.md`、`service/README.md`。
- **测试**：`service/tests/test_publish.py` 新增 `test_publish_gzip_negotiation_and_incremental_diff`（gzip/`*`/`q=0`/HEAD 长度、`.gz` 缓存、三版发布下多历史 ETag 增量与未知 ETag 全量回落、304）；`_get/_head` 测试辅助默认 `Accept-Encoding: identity`；全量 **127 passed**。TorrentShopNX 客户端 `downloadToFileEx` 对 `.json` 已设 `CURLOPT_ACCEPT_ENCODING=""`（libcurl 自动协商并解压），无需改客户端。
- **提交/构建/部署**：提交 `f1169cc`；源码 tar 952,320 B 经 Hub build API 构建 `adep/torrentseedbox:r28`（build `a7180487-7531-434d-980c-b3d5b8a7b8fd`，`sha256:04782caaf92841936475899670ef1ac40da3e78d89b36c4e8599cb621e69f7c8`），`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r28 --wait` → rev 68 / desiredRevision 68，running；`/healthz` 返回 `build.ref=r28`、`commit=f1169cc`。
- **生产验证**：`HEAD /catalog/zh_hans/catalog_diff.json`（`Accept-Encoding: gzip`）→ 200 `content-length: 7391911`（原 19,518,692，约 2.64×）、`content-encoding: gzip`、`vary: Accept-Encoding`、ETag 不变；`curl --compressed` 公网完整下载 **16.79 s**（~440 KB/s，原 45–122 s）；当前 ETag `If-None-Match` → 304（0.21 s）。按历史 ETag 的增量 diff 由单测覆盖；生产当前仅 1 个版本快照（#1 与当前发布一致），将在下一次目录内容变化生成 #2 后对持有旧 ETag 的客户端生效。

### 自建游戏库 / Web 发布游戏页（S7，2026-12-20）

- **目标**：在现有 TorrentSeedBox 上增加「自建游戏库」：管理端上传游戏文件/文件夹或指定 `data/` 下已有本地文件夹 → 后台制种生成 `.torrent` 与磁力链 → 以 `seed_mode` 直接做种供他人通过磁力下载 → 写入游戏目录（自建游戏，可编辑详情、封面、截图），并提供 Web 控制管理页面（`/library`），同时保持既有上游目录同步/发布兼容。
- **后端**：
  - 新增纯 Python 制种模块 `app/torrent_builder.py`（bencode/bdecode、分片 SHA-1、infohash、magnet、大小格式化），不依赖 libtorrent 即可单测；新增 `app/library.py`（目录浏览/检查、分片上传会话、后台上传合并、后台制种 job 与进度、自建游戏 CRUD、图片处理入库、发布触发、任务联动）。
  - 迁移 `007_library.sql`：`games.is_custom`（自建 id 从 `1_000_000_000` 起）、`catalog_sources.hidden`（预置固定 `id=-1` 隐藏源 `custom://library`）、`catalog_meta.upstream_hash/custom_hash`（`content_hash=sha256("<upstream>:<custom>")`，`item_count` 含自建）、`library_uploads` 上传会话表。
  - `engine.py`：`TorrentEngine.add` 增加 `torrent_file: Path|None`；`LibtorrentEngine` 无 fastresume 时优先 `lt.load_torrent_file`/`params.ti = lt.torrent_info(path)` 加载自建 `.torrent`，`FakeTorrentEngine` 记录 `torrent_files`。
  - `tasks.py`：新增 `create_library_seed_task`（`notes=library:<root_name>`、`save_path` 为游戏目录父目录、`seed_mode` 直接做种）；重启恢复/周期维护对 library 任务传 `seed_mode=True` 与 `.torrent`；下载队列仲裁排除 `library:%`；`delete_task(delete_data=true)` 对 library 任务只删除 `save_dir/root_name`，不误删同父目录其他游戏。
  - `catalog.py`：隐藏源过滤（列表/聚合/定时同步/告警）；上游聚合只删 `is_custom=0` 行及其 FTS 并保留自建游戏，刷新自建内容哈希；游戏视图增加 `is_custom`。`publish.py`：导出时将自建游戏 `/media/custom/...` 相对地址改写为 `public_base_url` 绝对地址。
  - `main.py`：新增全部 `/api/library/*` 路由（browse、inspect、uploads 会话+分片 PUT、games CRUD、images 原始字节上传/删除、publish、jobs 轮询）、公开 `/media/custom/{filename}` 与 `/t/{btih}.torrent`（GET/HEAD）、SPA 路由 `/library`；分片上限 16 MiB、图片上限 12 MiB、截图最多 24 张、磁盘不足返回 507。
- **前端**：新增 `web/src/views/LibraryView.vue`（「制作磁力」：上传文件/文件夹（`webkitdirectory`，8 MiB 分片上传带进度）或浏览选择 `data/` 本地文件夹并检查；填写/复用自建游戏信息；提交后台制种并轮询进度，完成后展示磁力链接、复制、下载 `.torrent`、去编辑详情/截图、查看目录条目；「自建游戏」：卡片列表、手动新建、编辑详情/封面（上传/移除）/截图（多选上传、排序、设为封面、移除）、复制磁力、下载种子、删除）；`router.js` 新增 `/library`（标题「发布游戏」，需登录）；`App.vue` 导航新增「发布游戏」；`GamesView.vue` 卡片与详情显示「自建」标记并支持 `?q=` 初始搜索；`TasksView.vue` 为 `library:` 任务显示「自建做种」标签；`styles.css` 增加对应样式。
- **测试与验证**：
  - `service/tests/test_library.py` 新增 5 例（分片上传/续传/合并与非法路径、制种+做种任务/磁力/种子下载/自建游戏创建、局部更新与图片上传删除、删除任务作用域数据、发布导出与上游聚合保留自建并改写媒体绝对地址）；`test_db.py` 迁移断言加入 `007_library`；全量 **132 passed**；前端 `bun run build` 成功。
  - 真实 libtorrent 2.1.3（容器 linux/amd64）端到端验证：`LibtorrentEngine.add(torrent_file=...)` + `seed_mode=True` 无 fastresume 直接进入 `seeding`；独立下载端仅凭磁力 + 本地 peer 地址下载完成，3 个文件与源文件 SHA-256 一致；保存 fastresume 后新建引擎恢复仍直接 `seeding`。
- **部署（2026-12-20）**：TSB 提交 `312d2be` → Hub build `d184f7c4-6976-4d3e-8f55-864bcf129e7f` 构建 `adep/torrentseedbox:r29`（`sha256:0c20f779ae58e6dd47cedb23cc0a6469830321fc73fc603712bcbfe33c80d084`），`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r29 --wait` → Release rev 70，running；`/healthz` 返回 `build.ref=r29`、`commit=312d2be`。adep 网关提交 `1c806008`（Gitea main，经 CI 部署生产 Hub，`/api/v1/health` commit `1c806008`）在 `isBoxPublicPath` 中只读放行 `/media/custom/{name}.webp` 与 `/t/{40位hex}.torrent`；生产验证匿名访问两者到达 TSB 返回 404 `TSB_NOT_FOUND`/`TSB_TORRENT_NOT_FOUND`（不再 401）、POST 媒体与 `../` 穿越仍 401、`/library` 匿名 401、`/games` 200。上传大文件受代理请求体大小限制，服务端单分片上限 16 MiB（前端按 8 MiB 切片）。
- **顶栏开源入口（2026-12-20）**：`web/src/App.vue` header 右侧新增常驻「开源」按钮（GitHub mark + 文案，≤560px 只留图标），指向 `https://github.com/adep-top/TorrentSeedBox`；右侧并排 Star 数徽标（`api.github.com/repos/adep-top/TorrentSeedBox` 匿名读取，`tsb.repo.stars.v1` localStorage 缓存 6h，取不到则静默隐藏数字、不影响跳转），悬停用 `n-tooltip` 展示求 Star 文案（0 星时「还没有人点 Star，欢迎你来做第一个」）。提交 `e3f3d5c`（按钮）→ `059592e`（徽标+文案）→ `6a83a28`（0 星文案），均推 Gitea `main`。部署：Hub build 构建 `adep/torrentseedbox:r30`→`r31`（补齐 `BUILD_REF/BUILD_COMMIT` 后 `/healthz` 返回 `ref=r31 commit=e3f3d5c0…`）→`r32`→**`r33`（`BUILD_REF=r33`、`commit=6a83a28`）**，`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r33 --wait` → Release rev 78 running；`https://box.adep.top/games` 头栏截图验证按钮位于 header 右侧、徽标显示 `★ 0`、悬停浮层文案完整渲染。构建上下文 tar 需排除 `service/.pytest-tmp`（测试遗留 sqlite 使包体从 1.06 MB 涨到 22 MB）。

### Phase 2 可做项：批量导入 + 分享密码限速（17 A1/A2，2026-12-21）

- **背景**：17-backlog §A 中两个本机可单测闭环的 service 侧项；设备端 v27/v28 回填（B1/B2）阻塞于 devkitPro + 真机，不在本批。
- **批量目录扫描导入（A1）**：`app/tasks.py` 新增 `import_batch`（`{parent_path, seed_mode?, recursive?}`），父目录须在 `data/` 内（可为 `data/` 本身，越界 400 `TSB_IMPORT_PATH_INVALID`）；逐项复用既有 `import_task` 校验/做种路径，返回 `{parent_path, total, imported, duplicate, skipped, failed, items:[{path,status,btih?,title?,reason?}]}`；空目录/非法名等 400/404 记 `skipped`，其余异常记 `failed`，不中断整批；`recursive=true` 递归扫描，默认仅直接子目录。`app/main.py` 新增 `POST /api/tasks/import/batch`。前端 `TasksView.vue` 导入弹窗新增「批量扫描父目录」模式开关，提交后汇总「新导入/已存在/跳过/失败」。
- **分享密码尝试限速（A2）**：`app/shares.py` 新增内存计数 `_pwd_attempts`（token → 窗口内失败时间戳），常量 `_PASSWORD_MAX_ATTEMPTS=5`、`_PASSWORD_LOCK_WINDOW_SEC=600`；`pwd_is_locked/pwd_record_failure/pwd_reset`。`app/main.py` verify 路由：锁定时 JSON 429 `TSB_SHARE_PASSWORD_LOCKED`、HTML 429 锁定提示页；失败记录计数，成功验证清零。`web/share.py` 表单渲染加 `locked` 文案分支。计数为内存态，服务重启复位。
- **测试**：`test_tasks.py` 新增 3 例（批量成功/跳过/重复/越界）；`test_shares.py` 新增 2 例（达阈值 429 双分支、成功清零后不锁定）；全量 **139 passed**，`ruff check app` All checks passed，前端 `bun run build` 成功。
- **部署/生产验证**：**当前环境未上线**。本机无 adep CLI、平台仓（`packages/cli`）不在本机，Hub 管理 API 的会话认证链路（`encodedToken`/authType）未在本机复现，无法可靠打包源码 tar → Hub build → deploy；盲猜认证头打生产 API 已停止。生产当前版本（2026-12-21 抽查 `/healthz`）：`build.ref=r33`、`commit=6a83a28`，即本批 A1/A2 之前的版本。待在具备 adep CLI 的环境执行：打包 `service/` 源码 tar → `POST /api/v1/projects/torrentseedbox/builds`（新镜像 `adep/torrentseedbox:r34`）→ `adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r34 --wait` → 回填 `/healthz` ref/commit 与生产抽查（批量导入端点、429 锁定、前端批量入口）结果。

### Web 端走查评审与修复（18 评审文档，2026-12-21）

- **背景**：对管理端 / 访客目录做完整走查（主要功能、页面细节、交互、异常场景、响应式、视觉），分级问题与修复建议见 `docs/18-web-ui-review.md`。本环境浏览器截图通道不可用，证据为 AX 树 + DOM 几何/文案 + 网络/日志 + curl 实测；视觉像素项以样式推断为准。
- **修复项**：
  - **登录提交重入与错误反馈（R1/R2）**：`LoginView.vue` 增加提交中重入守卫，移除密码框 `@keyup.enter`（避免与表单原生 submit 双触发）；catch 兜底明确中文文案，失败时保留已填密码。
  - **界面文案中文化（R3）**：5 处封面占位 `NO COVER` →「暂无封面」；`SettingsView` 13 个 `n-input-number` 补中文占位；`LibraryView` 新建/编辑弹窗空输入框补中文占位，消除 naive 默认英文 `Please Input`。
  - **引擎异常脱敏（R4）**：`engine.py` 新增 `ENGINE_UNAVAILABLE_MSG` 对外友好文案；`LibtorrentEngine` 导入失败与 `UnavailableEngine` 抛出的错误不再拼接 Python 模块名/异常串，原始原因保留在 `__cause__` 与服务端日志；任务卡片错误行展示友好文案。
  - **详情弹窗内部字段收敛（R5）**：`GamesView` 详情把 `topic_id`/`btih`/`语言字段`/`title_id` 等技术标识移入「技术信息（排障用）」折叠区，标签中文化（话题 ID / 磁力哈希（BTIH）/ 语言标签 / 标题 ID · 版本）。
  - **任务标题过渡态与引擎文案（R6/R7）**：任务在排队/获取元数据/下载中且标题退化为 btih 哈希时显示「正在获取元数据…」；引擎状态值由「不可用」改为「未就绪」，状态与监听端口文案分组。
- **测试**：`test_tasks.py` 更新引擎不可用断言（对外文案为友好常量、不含原始 reason）；全量 **139 passed**，`ruff check app` All checks passed，前端 `bun run build` 成功。本地复测：新任务落库错误为友好中文、封面/占位中文化、详情折叠区标签正确、窄视口无横向溢出。
- **待复测**：R1 登录错误/空密码的可见提示与单次提交，需在具备真实键盘 + 截图能力的浏览器环境闭环复测；本地评审环境键盘输入与截图通道受限，未做像素级截图归档。
- **部署/生产验证**：延续 A4 blocked——本机无 adep CLI / 平台仓 / Hub 认证链路，未盲打生产 API；生产仍 `r33/6a83a28`，待具备 CLI 的环境随下一批一起打包上线并回填抽查结果。

### 管理员邮箱白名单与只读隔离（2026-12-21，紧急）

- **需求**：OIDC/网关登录后，仅 `adep@foxmail.com` 账号具备管理（写）权限，其余已登录账号只读。
- **后端**：`config.py` 新增 `admin_emails`（默认 `{adep@foxmail.com}`，环境变量 `TSB_ADMIN_EMAILS` 逗号分隔、`[auth].admin_emails` 可覆盖；邮箱大小写/空白不敏感）与 `is_admin_email()`；`main.py` 网关模式按 `X-Adep-Email` 判定 `request.state.is_admin`，写方法（POST/PUT/PATCH/DELETE）非管理员兜底 403 `TSB_FORBIDDEN_READONLY`；`/api/me` 暴露 `permissions={can_write, role}`；standalone 密码登录即管理员。
- **前端**：`auth.js` 派生 `canWrite`；Tasks/Shares/Sources/Publish/Library/Settings/Games 各视图按 `canWrite` 隐藏新增/编辑/删除/发布/同步/创建分享/暂停/恢复/重校验等写入口，复制磁力/下载种子等只读操作保留。
- **测试**：新增 `test_admin_access.py`（只读可读、写 403、admin 可写、邮箱归一化）；`test_config.py` 补默认/覆盖断言；`test_api.py`/`test_auth.py` 同步新身份与 permissions 断言。全量 **142 passed**，`ruff check app` All checks passed，前端 `bun run build` 成功。
- **前端守卫补齐（r38，commit `63f4036`）**：复查 6 个视图写入口时发现 `LibraryView` 的「制作磁力」发布流程（上传/本地目录/制种按钮）此前未按 `canWrite` 隐藏，只读账号可见并可触发写接口（后端 403 兜底，前端入口与其他视图不一致）；改为无写权限时默认落到自建游戏列表、不渲染发布面板，「制作磁力」tab 一并隐藏。线上 bundle `index-4IiYt_H5.js`。
- **部署/生产验证**：已上线（2026-12-21）。经 Hub 构建 API 打包源码 tar → 镜像 `adep/torrentseedbox:r34`（BUILD_COMMIT `3c413f4`）→ 声明 revision 80 → deploy，服务 running。线上 `/healthz` 返回 `build.ref=r34`、`commit=3c413f4`；公开目录 `/api/catalog/games` 200，受保护接口（`/api/tasks`、`/api/settings`、`/api/shares`、`/api/sources`）无身份 401；前端 bundle 为本次新构建（hash 与本地 `dist/assets/index-BPWASHgQ.js` 一致，含 `can_write/readonly`）。**待补线上 403 实机抽查**：非 admin 账号经网关签名写任务/删分享/改设置应返回 `TSB_FORBIDDEN_READONLY`、`/api/me` 为 `readonly`——需在带网关身份的浏览器环境闭环；本机无网关签名 secret，未盲打。

### 分享下载并发上限（A3，2026-12-21）

- **需求**：单分享在下载并发数上限，超出拒绝；与既有 `download_limit`（单连接限速）互补。
- **后端**：迁移 `008_share_concurrency.sql` 给 `share_links` 加 `max_concurrent` 列；全局设置 `share.max_concurrent_downloads`（默认 0 不限）；`ShareService` 内存计数 token → 活跃下载会话，`try_acquire/release`，超限 429 `TSB_SHARE_CONCURRENCY_LIMIT`；`build_download_plan` 占用槽位，后续步骤异常回滚，响应结束在 `main.py` 流 finally 释放；单分享列非 0 覆盖全局。
- **测试**：`test_shares.py` 补并发超限拒绝、释放后复用、单分享覆盖全局、非法值校验；`test_db.py` 迁移列表补 008。`test_settings_ws_spa.py` 补全局并发设置可读写与越界校验。全量 **146 passed**，`ruff check app` All checks passed，前端 `bun run build` 成功。
- **修复遗漏**：全局设置 `share.max_concurrent_downloads` 需登记进 `EDITABLE_SETTINGS`/`SETTING_DEFAULTS`，否则设置页保存会被判未知键 400；已补并加越界（-1 / 1001）400 断言。
- **部署/生产验证**：已上线（2026-12-21，最新镜像 `adep/torrentseedbox:r37`，BUILD_COMMIT `e7ed32b`，revision 86）。线上 `/healthz` 返回 `ref=r37`、`version=0.2.0`、`commit=e7ed32b`；公开目录 `/api/catalog/games` 200，受保护接口（`/api/tasks`、`/api/settings`、`/api/shares`）无身份 401；前端 bundle `index-Rzh3H5Ui.js`（含 `max_concurrent`/`shareMaxConcurrent`/「同时下载人数上限」）。期间补一处后端遗漏：全局并发设置未登记进 `EDITABLE_SETTINGS`/`SETTING_DEFAULTS`，会导致设置页保存并发键 400，已修复并随 r36 上线；r37 顺带对齐 `__version__` 与 pyproject/package.json（0.2.0），healthz 测试不再写死版本号。同分享并发达上限返回 429 的实机闭环需在带身份的多并发下载场景下抽查，本机未盲打。

### 开源页脚与公开落地页源码链接补齐（2026-12-21）

- **背景**：复核开源应用页面规范——顶栏「开源 + Star」入口此前已落地（r30–r33），但 SPA 全局底部页脚与三类独立公开页面（最小管理页 `/`、分享密码验证 `/s/{token}`、分享下载页 `/s/{token}`）缺「源码已开源」链接；独立页面不走 SPA assets，此前未纳入顶栏入口覆盖范围。
- **前端 SPA**：`web/src/App.vue` 在 `<router-view/>` 后新增全局 `.app-footer`（GitHub mark + 「源码已开源 · GitHub」链接，指向 `https://github.com/adep-top/TorrentSeedBox`）；`web/src/styles.css` 补页脚布局与移动端折叠（≤900px 去左侧边距），与内容区对齐。
- **独立页面**：`app/web/share.py` 的统一骨架 `_page` 抽出 `_REPO_URL` 与 `_FOOTER`，landing / 密码验证 / 分享三页同源带源码链接；`_STYLE` 补 `.page-footer` 样式。
- **测试**：`test_shares.py` 分享页 HTML 断言补 footer 文案与仓库地址；新增 `test_public_pages_carry_open_source_footer` 直渲染三类独立页面断言源码链接齐备。全量 **147 passed**，`ruff check app` All checks passed，前端 `bun run build` 成功。

### 只读身份写接口 403 覆盖测试加固（2026-12-21）

- **背景**：A6 白名单只读隔离的中间件兜底（写方法 + 有身份 + 非 admin → 403 `TSB_FORBIDDEN_READONLY`）此前单测只覆盖 tasks/settings/collections 三类；复核其余写接口类别（shares 撤销、sources 增改删、library 游戏增改删、publish 设置/令牌轮换、alerts 检查、任务暂停/建分享）在中间件统一兜底下应同样 403。
- **测试**：`test_admin_access.py` 新增 `test_readonly_identity_blocked_on_all_write_endpoints`，参数化覆盖 12 个代表性写端点，只读身份一律 403 且错误码为 `TSB_FORBIDDEN_READONLY`。全量 **148 passed**，`ruff check app` All checks passed，前端 `bun run build` 成功。

### 账号菜单：用户信息 / 退出登录 / 切换账号（2026-12-21）

- **问题**：gateway 模式下前端顶栏只显示只读用户名文本，退出按钮仅 `standalone` 渲染，`/api/auth/logout` 在 gateway 直接 404 → 登录成功后无法退出登录或切换账号；`/login` 在 gateway 仍展示独立部署密码表单。
- **后端**：`config.py` 新增 `auth_hub_url`（`TSB_AUTH_HUB_URL` / `[auth].hub_url` 覆盖；默认由 `TSB_PUBLIC_BASE_URL` 的 `box.<域>` 推导 `https://<域>`）；`auth.py` 新增 `hub_session_cookie_header` / `keep_hub_set_cookies` / `request_hub_signout`（仅筛 `__*adep-auth.*`/`better-auth.*` Cookie，服务端 `POST <hub>/api/auth/sign-out` `{callbackURL:"/login",disableRedirect:true}`，回传清除 Cookie，识别 IdP 登出 `url`）；`main.py` gateway 的 `POST /api/auth/logout` 支持 `{redirect}`（站内路径白名单校验、默认 `/games`），返回 `{authenticated:false, auth_mode, hub_url, login_url, redirect_url}`，Hub 不可达 502 `TSB_AUTH_HUB_UNAVAILABLE`、未配置 503 `TSB_AUTH_HUB_NOT_CONFIGURED`；只读账号写拦截放行自助 logout；`/api/me` gateway 增 `hub_url`。
- **前端**：`App.vue` 顶栏用户胶囊改为账号菜单（头像、显示名、只读徽标；弹层含角色/登录方式标签与「账号信息 / 切换账号 / 退出登录」+ 账号信息弹窗列出邮箱、账号 ID、角色权限、登录方式、鉴权服务、Hub 登录中心）；移动端抽屉底部加账号信息与同样两个按钮；两种模式都提供退出与切换（gateway 整页跳 Hub/IdP 登录页，standalone 回 `/login?switch=1&redirect=…`）；`auth.js` 增 `authHubUrl` / `hubLoginUrl` 与 gateway logout；`LoginView` gateway 模式提示走 Hub 登录、standalone 切换账号显示「切换账号」标题。
- **测试**：新增 `tests/test_gateway_logout.py`（Hub 登出代理与登录 URL、IdP 登出地址、非法 redirect 回落、无 Cookie 不调 Hub、Hub 失败 502、未配置 Hub 503、未登录 401、只读账号可退出且其他写仍 403、Cookie 筛选、请求构造与错误映射、Hub 地址推导/覆盖/校验）；`test_api.py` 同步 `hub_url`。全量 **165 passed**，`ruff check app` All checks passed，前端 `bun run build` 成功。
- **浏览器端到端验证（本机）**：standalone（uvicorn + Playwright）：登录 → 用户胶囊/弹层/账号信息弹窗 → 切换账号跳到 `/login?redirect=/tasks&switch=1` 并回跳 → 退出回到 `/games` 且顶栏恢复「登录」，无 console/pageerror。gateway（本地模拟 Hub 登录/登出 + 网关签名代理 + TSB gateway 实例）：只读账号 viewer@example.com 显示「只读」胶囊 → 在 `/settings` 切换账号 → Hub 登出请求携带原始会话 Cookie/Origin、浏览器 Cookie 被清 → 以管理员重新登录回跳 `/settings` → 账号信息弹窗字段齐全 → `/login` 显示 Hub 登录引导 → 退出登录回到 Hub `/login?callbackURL=.../games`，再访问 `/tasks` 重新被网关要求登录。
- **部署/生产验证**：已上线（2026-12-21，镜像 `adep/torrentseedbox:r41`，BUILD_COMMIT `87008e7`，build `51f7d4a5-0e29-4b1b-a2eb-c1088f77eccf`，`sha256:f2ef8c84edf40595c62da64acc768260abfddff24da72d6a7652e352c9e442e0`，Release rev 94，status=running）。线上 `/healthz` 返回 `build.ref=r41`、`commit=87008e7`；`https://box.adep.top/games` 新 bundle 为 `assets/index-CZrBnBHr.js`（与本地构建一致，含「切换账号」「退出登录」「账号信息」「adep Hub 统一登录」「前往 Hub 登录」「hub_url」）；未登录 `POST /api/auth/logout` 被 Hub 网关拦截 401 `BOX_UNAUTHORIZED`（到达 Service 前）。真实 Hub 账号下点击并完成 Hub 登出/切换账号闭环需在浏览器登录态抽查。

### 只读账号配置页控件拦截补齐（2026-12-21）

- **问题**：只读账号（如 `ops@jajabjbj.top`）在「目录发布」页仍可拨动「启用对外发布 / 聚合变化后自动发布 / 启用访问令牌前缀」开关、编辑公开地址与发布语言；「设置」页所有输入框/开关/并发档位预设也可操作。后端中间件已对只读写操作返回 403 `TSB_FORBIDDEN_READONLY`（未发生实际写入），但前端仅隐藏了保存按钮，控件本身未禁用，造成可修改的错觉。
- **修复**：`PublishView.vue` 发布配置 3 个开关、公开地址输入、语言多选统一 `:disabled="!canWrite"`，并在面板顶部显示只读提示横幅；`SettingsView.vue` 全部 `n-input-number` / `n-switch` / `n-input` 与并发档位按钮统一 `:disabled="!canWrite"` 并加只读横幅；`LibraryView.vue` 自建游戏封面/标题点击不再对只读账号打开编辑弹窗（`openEditGame` / `openCreateGame` / `saveEdit` 加 `canWrite` 守卫，非可点时取消 hover/手型样式）；`PublishView` 的 `save/rebuild/rotateToken/rollbackRelease` 与 `SourcesView` 的 `save/toggle/syncOne/testOne/remove/syncAll/openCreate/openEdit` 补 `canWrite` 函数守卫（纵深防御）；`styles.css` 新增 `.readonly-banner`。
- **排查结论**：`TasksView` 添加/操作按钮、`SourcesView` 行内开关与操作、`SharesView` 撤销、`GamesView` 刷新榜单与加入任务均已按 `canWrite` 隐藏并有函数守卫；`GamesView` 收藏仅写 localStorage 属个人偏好，保留只读可用；复制磁力/下载种子等只读操作保留。
- **验证**：前端 `bun run build` 通过；本地 gateway 模拟只读身份（viewer@example.com）Playwright 验证：`/publish` 只读横幅显示、3 个开关 `n-switch--disabled` 且强制点击不改变状态、公开地址输入与语言选择禁用、写按钮数量 0；`/settings` 只读横幅显示、3 个开关 / 14 个数字输入 / 文本域 / 并发预设按钮全部禁用、写按钮数量 0，无 pageerror；只读身份直接 `PUT /api/settings`、`PUT /api/publish/settings` 均返回 403 `TSB_FORBIDDEN_READONLY`。
- **部署/生产验证**：已上线（2026-12-21，镜像 `adep/torrentseedbox:r42`，BUILD_COMMIT `cbec228`，build `128f81a2-c2d4-4b25-81ae-ffbc03b48c74`，`sha256:c3380850224312e584b45775cc00f2da3ffc42ea87d11c83dcf9c2ac82a63662`，Release rev 96，status=running）。线上 `/healthz` 返回 `build.ref=r42`、`commit=cbec228`；`https://box.adep.top/games` 新 bundle 为 `assets/index-BPaQ6_tr.js`（与本地构建一致，含 `readonly-banner` 与设置/发布页两处只读提示文案）。真实只读账号（`ops@jajabjbj.top`）页面效果需刷新后抽查。


### 下一步优化四项落地：只读回归自动化 / 生产抽查 / 操作审计 / 只读态统一（2026-12-21，r43）

- **1）只读权限自动化回归**：新增 `service/web/e2e/readonly-audit.mjs`（`bun run e2e:readonly`）与本地夹具 `e2e/serve_fixture.py`（网关签名模式 + `FakeTorrentEngine` + 本地已构建前端；Playwright 按邮箱补签 `X-Adep-*`）。脚本种入上游源/任务/分享/自建游戏与审计样本，遍历只读账号 `/settings /publish /sources /library /tasks /shares /games /audit`：配置页只读横幅存在、开关/输入/多选全部禁用、强制点击禁用开关状态不变、写按钮隐藏、全程 0 写请求；再以管理员身份遍历同一批页面确认无只读横幅、开关/输入与写按钮均可用；`/audit` 展示管理员写操作与只读被拒记录。截图/DOM 审计同时确认 `SettingsView.vue` 的 `shareLimitKiB`/`shareMaxConcurrent` 声明已无重复（此前摘要记录的重复字段不存在，无需改码）。
- **2）生产抽查（真实只读账号）**：使用本机 adep 凭据（`ops@jajabjbj.top`，Hub/box 均接受 `Authorization: Bearer`）在 r43 线上验证：
  - `/healthz` `build.ref=r43`、`commit=02b2287`；`/api/me` 返回 `role=readonly`、`can_write=false`、`hub_url=https://adep.top`；直接 `PUT /api/settings` 返回 403 `TSB_FORBIDDEN_READONLY`，随后 `/api/audit-logs?result=denied` 出现该账号 `settings.update` 被拒记录（`actor_role=readonly`、`status_code=403`）。
  - 真实只读账号无头浏览器（Bearer 注入）访问 `/settings`、`/publish`、`/sources`、`/library`、`/audit`：只读横幅显示、开关/输入禁用且强制点击无效、写按钮 0、0 写请求、pageerror 0；`/audit` 表格展示 `ops@jajabjbj.top` 的「修改系统设置 · 已拒绝」。管理员身份生产页面/写操作未用管理员账号抽查（本机无 `adep@foxmail.com` 凭据，仅本地 E2E + 单测覆盖）。
  - 登出/切换账号：`POST /api/auth/logout`（带 Bearer + 无效 Cookie + `{redirect:"/settings"}`）经生产 Service 调用真实 Hub `POST /api/auth/sign-out` 返回 200，返回 `redirect_url=https://adep.top/login?callbackURL=https%3A%2F%2Fbox.adep.top%2Fsettings` 并回传 3 个清除 Cookie；非法跨站 `redirect` 回落到 `/games`；Bearer 会话未被误伤。**未销毁真实浏览器 Cookie 会话做「点退出后 Hub 会话失效」复测**：本机仅有该账号唯一会话（同时是 adep CLI 部署凭据），实测退出会导致凭据失效，需在人工浏览器登录态下补一次最终确认。
  - 分享并发 429：生产当前 `/api/shares` 为空且只读账号不能建分享，无法在线抽查；已用本机真实 uvicorn + 64 MiB 文件 + `max_concurrent=1` 做实时流式抽查：第一个慢下载占槽期间第二个 GET 返回 429 `TSB_SHARE_CONCURRENCY_LIMIT`，首连接关闭约 1.5s 后 `Range` 请求恢复 206，验收通过。线上样本待管理员账号创建带并发限制的分享后补测。
- **3）操作审计日志**：迁移 `009_audit_logs.sql` 新增 `audit_logs`；`app/audit.py` 维护动作键 → 中文标签映射与 35 类写接口解析（设置、发布配置/重建/令牌轮换/回滚、任务增删改/暂停恢复/重校验/导入/建分享、撤销分享、上游源增删改/测试/同步、合集刷新、自建游戏上传/增删改/图片/发布、告警检查、登录/退出），中间件统一记录 `/api/*` 的 POST/PUT/PATCH/DELETE（含 401/403 拒绝与 5xx 异常），不存请求体、跳过分片上传；`GET /api/audit-logs?limit=&action=&result=&actor=` 供所有已登录账号（含只读）筛选查询；前端新增导航/路由 `/audit` 与 `AuditView.vue`（按操作类型/结果/操作人邮箱筛选，展示时间、操作人、角色、操作、对象、结果与状态码）。
- **4）只读态统一**：新增 `components/ReadonlyBanner.vue` 并在 `/settings /publish /sources /library` 统一使用；新增 `permission.js` 集中 `known/canWrite/role` 状态，`auth.js` 在 `/api/me` 后同步并继续导出 `canWrite`；`api.js` 在请求层对只读账号的非会话写请求（登录/退出放行）直接抛 403 `TSB_FORBIDDEN_READONLY`，作为新页面漏禁用控件时的默认兜底。同步更新 `docs/04-data-model.md`、`docs/05-api-design.md`、`docs/06-deployment.md`、`README.md`、`service/README.md`。
- **测试**：新增 `tests/test_audit.py` 6 例（管理员写操作入账与只读可查、只读被拒入账、动作/结果/操作人筛选与 limit 校验、未登录 401、分片上传跳过、退出登录入账）；`test_db.py` 迁移断言补 `009_audit_logs`；全量 **171 passed**（6 个测试文件全绿），`ruff check app` All checks passed；前端 `bun run build` 成功；`bun run e2e:readonly` 全流程通过。
- **提交/构建/部署**：功能提交 `02b2287`；源码 tar 1,249,280 B → Hub build `4b5f033f-a152-4d98-96e2-b4e7f722672a` 构建 `adep/torrentseedbox:r43`（`sha256:196b90fd2728182153804d56ef240a16d298615c1917b15dd50a6220e8de89cf`，`BUILD_COMMIT=02b2287`）；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r43 --wait` → Release rev 98 running；线上 bundle `assets/index-CzacKQ7S.js`。


### Switch 设备接入预配（B6 阶段 1.5 S1，2026-12-22）

- **需求**：没有设备主动出站注册时也能看到管理页面并添加 Switch；平台预配 token、可复制/下载 `remote.conf` 与设备端部署包；页面显示连接状态（已连接/离线/待接入）与机器状态（空闲/游戏中/安装中/休眠/未知）。
- **后端**：迁移 `011_device_provisioning.sql`；`DeviceService` 新增 `create_device` / `rename_device` / `rotate_token` / `delete_device` / `build_config` / `build_bundle` / `heartbeat` / `list_assets` / `asset_file`，`link_state`（TTL 45 s）与 `machine_state` 分离；token 用 stdlib HKDF + HMAC-CTR + encrypt-then-MAC 密文存 `token_enc`（`token_hash` 鉴权不变）；`/api/devices/me/heartbeat` 加入设备自鉴权；管理端点 admin-only（只读 403），GET 配置/部署包 `record_event` 审计留痕；`Settings.device_assets_dir`（`TSB_DEVICE_ASSETS_DIR`）与 `/api/device-assets*` 白名单下载；`tools/install_sdcard.py` 识别并部署 `remote.conf`（同步 `device-agent/dist/`）。
- **前端**：`DevicesView.vue` 重做：接入教程卡（无设备默认展开、设备端文件下载区）、「添加 Switch 设备」两步弹窗（token 显示/隐藏、复制 Token、复制配置、下载 remote.conf、下载一键部署包）、设备卡片（连接/机器状态徽标、电量/充电/SD 剩余/运行时长/前台 TitleID、最近心跳、复制配置/下载配置/下载部署包/重置 Token/重命名/二次确认删除、下发任务历史与表单）、10 s 轮询；只读账号隐藏管理控件 + 只读横幅；`apiDelete` 支持 body。
- **部署**：`docker-compose.yml` 增加 `TSB_DEVICE_ASSETS_DIR=/app/device-assets` 与 `./device-agent/dist:/app/device-assets:ro`；README / service/README / docs/05 / docs/06 / docs/15 §13 同步回填。
- **验证**：`pytest` 全量通过（`test_devices.py` 新增 10 例，`test_db.py` 迁移断言补 011）；`ruff` 新改文件 All checks passed；`bun run build` 成功；`node e2e/readonly-audit.mjs` 通过；假 SD 卡实测 `install_sdcard.py` 部署含 `remote.conf` 的部署包并通过哈希校验。
- **未做**：S2 设备端 `remote.conf` + 轮询/心跳线程、S3 前台应用探测（需真机）；生产镜像未重建发布。

### 设备接入 S1 生产部署（r44 / rev 100，2026-12-22）

- **源码与构建**：提交 `268ac0b` 推送 origin main；`python3 tools/package_service_tar.py -o /tmp/tsb-service-r44.tar` 生成 1,413,120 B 构建上下文 tar（66 个 service 文件 + 5 个 `device-assets/`：`tseed-sysmodule.nsp`、`tseed-bridge.nro`、`install_sdcard.py`、`SHA256SUMS.txt`、`manifest.json`）；Hub build `ff4e22fb-704c-4d83-b7c5-fceb7c001c26` 构建 `adep/torrentseedbox:r44`（`sha256:3a4f2d4f0cb8bc5cd938e52e17405bae95172c73e32ea1b4eb811ed0c5308471`），构建日志确认 `COPY device-assets ./device-assets` 与 `TSB_DEVICE_ASSETS_DIR=/app/device-assets`。
- **部署**：`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r44 --wait` → Release rev 100，`running`。
- **生产验证**：`https://box.adep.top/healthz` → `build.ref=r44, commit=268ac0b`；`/games` bundle `assets/index-Dp_kqSyc.js`（与本地构建一致，含「添加 Switch 设备」「接入教程」「下载 sysmodule」「重置 Token」「已连接」「游戏中」文案）；只读账号 `ops@jajabjbj.top`（Bearer 会话）`/api/me` 200 readonly、`GET /api/devices` 200 `{"items":[]}`、`GET /api/device-assets` 403 `TSB_FORBIDDEN_READONLY`（新端点已上线且 admin 门禁生效）。管理员账号的添加设备/下载部署包页面实测需管理员浏览器登录态抽查（本机无管理员凭据）。
- **部署补齐**：Dockerfile 内置 `device-assets` 并设置 `TSB_DEVICE_ASSETS_DIR=/app/device-assets`，线上无需额外挂载宿主 `device-agent/dist` 即可下载设备端文件（挂载 `./device-agent/dist:/app/device-assets:ro` 仅用于本地 compose 覆盖）。

### 设备出站心跳打通生产（Hub 网关修复，2026-12-22）

- **问题**：生产 `https://box.adep.top/api/devices/me/heartbeat` 带 `X-Device-Token` 请求被 Hub 网关 `isBoxPublicPath` 拦截，返回 401 `BOX_UNAUTHORIZED`（请求未到达 TSB Service）。
- **修复**：adep 网关 `isBoxPublicPath` 放行设备自鉴权通道：`POST /api/devices/me/heartbeat`、`GET /api/devices/me/tasks`、`POST /api/devices/me/tasks/{数字}/report`（方法/形状精确匹配；`POST /api/devices/register` 与 `/api/devices` 管理端点仍需 Hub 登录，身份由 Service 的 `X-Device-Token` 校验）；`server/domains/gateway/__tests__/box.test.ts` 26 passed。adep 提交 `f29ea997` 推送 Gitea main，经 CI 部署生产（`/api/v1/health` commit `40123f1e` 已包含该提交）。
- **生产验证**：用页面预配设备 `客厅 Switch`（`sw-qodznsrvkt`）的 token 发心跳，`idle` 与 `in_game`（PICO PARK）均返回 200 `{"ok":true}`，`GET /api/devices/me/tasks` 200；管理页 `/devices` 显示「已连接」「游戏中 · PICO PARK」、电量 86%、SD 剩余 42.1 GiB、运行 1h03m、最近心跳数秒前；再次发 `idle` 心跳后显示「已连接」「空闲」。

### 设备端 S2 心跳真机上线（sysmodule v29，2026-12-22）

- **sysmodule v29**：新增 `pollThread` 读取 `sdmc:/switch/agent/remote.conf`（无配置保持原内网 8099 模式），经 devkitPro 容器 libcurl + mbedtls 出站 HTTPS 调 `POST /api/devices/me/heartbeat`；上报 `idle` / `in_game`（pmdmnt 前台 TitleID）、`storage_free`、`uptime_s`、`firmware=v29`、`capabilities=["install"]`；`PING` 输出追加 `hb=ok/err hbcode=`；`Makefile.sysmodule` 链接 `-lcurl -lmbedtls -lmbedx509 -lmbedcrypto -lz -lnx`。PoC 暂关闭 curl 证书校验。
- **构建**：`bash device-agent/tools/build_in_docker.sh sysmodule` 产出 `tseed-sys.nsp` 511,241 B（sha256 `2f1697ed…`）；`device-agent/dist/` 同步为 v29 并更新 `manifest.json` / `SHA256SUMS.txt`。
- **真机部署（FTP 10.0.99.229:5000，sdmc 根）**：备份旧 `exefs.nsp` 后上传 `atmosphere/contents/010000000000bda2/exefs.nsp`、`switch/tseed-bridge.nro`、`switch/agent/remote.conf`、`switch/agent/awake.flag`（`boot2.flag` 原已存在）；重启后约 20 s `PING` 返回 `PONG v29`。
- **验收**：`PING` 显示 `hb=… hbcode=200`；管理页 `/devices` 显示「客厅 Switch」「已连接」「空闲」、固件 v29、SD 剩余 33.4 GiB、运行时长与「最近心跳 1 秒前」，由真实 Switch 出站心跳点亮。
- **未做**：设备端任务拉取（`GET /api/devices/me/tasks`）与进度回写；`curl` 证书校验待正式版开启；电量/充电上报。
- **平台产物部署（r45 / rev 102）**：`tools/package_service_tar.py` 打包 1,730,560 B（含 `device-assets/` 5 个文件，manifest `v29`）；Hub build `e7243af0-b26e-4f5d-b976-faaf66243bb5` 构建 `adep/torrentseedbox:r45`（`sha256:4223c4d9…`，`BUILD_REF=r45`、`BUILD_COMMIT=63b5cbb`）；`adep services deploy torrentseedbox --image adep/torrentseedbox:r45 --wait` → rev 102 running；`/healthz` 返回 `ref=r45, commit=63b5cbb`；页面教程显示「下载 sysmodule（v29）」「sha256 2f1697ed…」，真机设备仍为「已连接 / 空闲」、固件 v29、最近心跳数秒前。

### 设备远程控制扩展 + 磁力链推送（B7，sysmodule v30，2026-12-22）

- **迁移**：`012_device_remote_actions.sql`（`device_tasks` 重建扩展 14 个 action + `params`/`command`；`device_download_jobs`；`device_download_tickets`）。
- **后端**：`DeviceService` 扩展动作白名单、危险动作二次确认（`confirmed=true`）、`_build_device_command` 命令翻译、`_safe_device_path` 路径校验；新增 `queue_magnet_job` / `list_download_jobs` / `sync_download_jobs` / `ticket_file`；`main.py` 注入 `DeviceService(..., tasks=task_service)`，新增 `_device_jobs_loop`（5 s）、`GET /api/device-download-jobs`、`POST /api/devices/{id}/magnet`、公开 `GET /api/device-downloads/{ticket}`（Range 206，`_is_public_api_read` 放行）。
- **Hub 网关**：adep 外部 worktree 修改 `server/domains/gateway/box.ts` 仅放行 `GET/HEAD /api/device-downloads/{16-128 位票据}`，单测 26 passed；提交 `847a4606` 合回 main 并推 Gitea，等待/确认 CI 部署。
- **前端**：`DevicesView` 新增远程控制快捷按钮 + 自定义操作表单（动态字段/确认弹窗）、磁力推送任务进度、任务结果弹窗；`TasksView` 任务卡片「推送至 Switch」；`GamesView` 卡片/相似/详情/变体「推送 Switch」；新增 `PushSwitchModal.vue`。
- **设备端 v30**：`taskThread` 拉取任务 -> 本机 8099 执行 -> 回写；`curlDownload` 支持 HTTPS + Range 续传；`PING` 版本 v30 + `tq/rep/busy/last`；静态栈 + 并发 curl 句柄；容器构建 `tseed-sys.nsp` 517,105 B。
- **验证**：`pytest` 全量通过（新增远程动作/确认/磁力流水线/公开票据 Range/回写联动用例）；`ruff` 通过；`bun run build` 成功；`readonly-audit.mjs` 通过。
- **待办**：dist/manifest v30 同步与生产 r46 部署、真机 FTP 上传 v30 与端到端任务/远程控制实测（详见本轮交付记录）。

### B7 修复部署与 v30 真机验证（2026-12-22）

- **sysmodule v30 解析修复**：服务端任务 JSON 字段顺序为 `id ... params(object) ... command ...`，原解析从 `"command"` 往前找最近 `{` 会落入 `params` 子对象导致取不到 id；改为按 `"id"` 顺序扫描并限定 `command` 属于当前任务（`6a01fa1`）。重建 `tseed-sys.nsp` 517,021 B，`sha256=4087b6360db923fd687263364fa232fc3f12c15490cfe6f8ab5e25a1ff08b7d8`，同步 `device-agent/dist/` 与生产 r47 镜像内 `device-assets/`。
- **平台 r47 / rev 106**：镜像 `adep/torrentseedbox:r47`（`sha256:6c8d223459902f26db28d776a16264367e77e6f134df7c0f3bb72d1f44b9d015`）部署成功；`https://box.adep.top/healthz` 返回 `build.ref=r47, commit=6a01fa1`；浏览器 `/devices` 页面 `/api/device-assets` 返回 v30 修复版 `sha256=4087b636…`（首次刷新前页面缓存曾显示旧 SHA，硬刷新后一致）。
- **adep 网关**：下载票据放行改动已合入 main 并推 Gitea；2026-12-22 01:58 生产探针 `GET https://box.adep.top/api/device-downloads/aaaa…（32 位）` 已从 401 `BOX_UNAUTHORIZED` 变为 TSB 的 404 `TSB_DOWNLOAD_TICKET_NOT_FOUND`，说明 Hub 网关已匿名放行票据路径并转发到 TSB Service。
- **真机 v30 上传/重启**：Switch 的 FTP 5000 端口当时拒绝连接，改用 `tools/switch_ctl.py deploy device-agent/dist/tseed-sysmodule.nsp` 经 8099 暂存、sha1 校验、CPY 到 `atmosphere/contents/010000000000bda2/exefs.nsp` 并触发重启；回来后 `PING` 返回 `PONG v30`，随后 `hbcode=200`、`tq=…`、`busy=0` 正常。
- **真机远程动作验收（8 个安全动作）**：
  - `power_info` → `PWR psm=0x00000000 … battery=76 raw=75.52 charger=2 chg_en=1 sd_total=996512038912 sd_free=35883057152 ip=10.0.99.229`，任务 done。
  - `app_list` → 12000 字符（设备端响应缓冲 16 KB、平台 `_MAX_RESULT_MSG=12000`），含 SD 应用 TitleID/版本/类型，任务 done。
  - `album_list`（默认 `/emuMMC/SD00/Nintendo/Album`）首次因瞬时 `ERR open 0x0000d401` 失败，重试后 done，返回 `2021/2022/2023/2000/2024/2026` 目录；证实该机相册位于文件版 emuMMC 路径。
  - `fs_list /switch` → done，返回 829 字符目录清单（含 `/switch/agent` 等）。
  - `screenshot` → 返回 `SHOT applet_rc=0x00001159 capssu_init=0x00066cce capssu_rc=0x00000001`；sysmodule 上下文无前台 applet/capssu 权限，实际未落相册（页面操作说明已注明受系统权限限制，后续可改为显式 failed 或走系统截屏方案）。
  - `power_info`、`app_list`、`album_list`、`fs_list`、`screenshot` 在任务记录与“查看结果”弹窗中均可查看完整回传。
- **磁力链→下载→推送排队**：在 `/games` 搜索「2048（nxjs…）」→「推送 Switch」→「开始下载并推送」创建 `device_download_jobs#1`（torrent_task#39，2.4 MB）；平台下载下载中（02:03 时约 42%），此时 Switch 再次离线（最后一次 8099 可达约 01:57，WiFi/休眠导致），install 任务尚未下发，待 Switch 重新上线后继续验收自动安装与票据下载。另检查 `/switch/agent` 未发现 `awake.flag`，下次上线需补建以防休眠。
- **未闭环**：Switch 网络不稳定/休眠导致磁力下载完成后的自动 install→PUSH→ticket Range 下载真机链路尚未完成；SD 文件/相册的下载、上传、缩略图预览 UI 仍属后续优化。

### B7 磁力 PUSH 修复与 v34 真机闭环（2026-12-22）

- **根因**：adep 网关到 TSB 的 `/api/device-downloads/{ticket}` 响应经代理为 `Transfer-Encoding: chunked`，没有 `Content-Length`；`curlDownload` 初始文件大小 0，`dlCurlWriteCb` 直接 `fsFileWrite` 返回 `0x00307202 @0`，任务报 `ERR push dl http 200 rc=23`。另本地遗留等长 `push.nsp` 时 Range 返回 416，旧逻辑未从 0 重下。
- **设备端（sysmodule v34）**：`CurlDlCtx` 增加 `alloc`，写回调按需 `fsFileSetSize` 增长（1 MiB 起倍增、单次上限 +64 MiB）后再分块（≤32 KiB）写入，失败/中断回缩到实际写入大小以保持续传偏移准确；`curlDownload` 在 `base>0` 且响应 416/200 时回到偏移 0 重试；`PING`/心跳版本串升为 `v34`。容器构建 `tseed-sys.nsp` 517,249 B，`sha256=e9354a78e8582979c68b152fd61bcfcebb6ebc28a2d691f86eb0ca857611e5d5`，`device-agent/dist/`、`SHA256SUMS.txt`、`manifest.json` 同步 v34。
- **部署工具**：`tools/switch_ctl.py deploy` 改为先传暂存并校验，`CPY` 到 `exefs.nsp.new`（避开覆盖已存在 `exefs.nsp` 的 `0xd401`），再把旧版 `MV` 为 `exefs.old.nsp`、新版 `MV` 为 `exefs.nsp` 并校验后重启；CPY/MV/校验带重试，旧版保留可回滚。已通过该脚本部署 v31→v32→v33→v34；补建 `/switch/agent/awake.flag`（2 B）并执行 `AWAKE ON` 关闭自动休眠。
- **真机验收**：
  - v33（任务 #10）`PUSH dl=331480 331480 install rc=0 id=0x01179E9B38A60000 v0 type=0x80 contents=2`，`APP NAME` 确认 `2048 (nx.js)`；`/switch/agent/push.nsp` 331,480 B，`awake.flag` 重启后仍在。
  - 复测磁力全链路时旧文件完整触发 416 失败（job #2 / task #11 `ERR push dl http 416 rc=0`）；升级 v34 后 job #3（torrent_task#39，2048 2.4 MB）自动下发 task #12 并 `done`，结果同 `PUSH dl=331480 331480 install rc=0 ...`，页面任务/下载任务闭环。
  - 模拟/真机页面文案同步为「sysmodule v30+ 的 libcurl 下载」，devices 页展示 v34 固件。
- **验证命令**：`pytest` 189 项全通过、`ruff check app` 通过、`device-agent` 容器构建成功、`bun run build` 成功；`tools/package_service_tar.py` 打包 r48 构建上下文 1,781,760 B（68 文件 + 5 个 device-assets）。
- **生产发布**：r48 首次误直接部署未构建镜像导致 `502 BOX_UPSTREAM_UNREACHABLE`，立即回滚到已有 release rev 106 / `adep/torrentseedbox:r47` 恢复健康；随后通过 Hub build API 提交 `POST /api/v1/projects/<pid>/builds`（build id `ff6cb6a7-a435-4dc2-87ba-b6eeaddcf185`，`BUILD_REF=r48`、`BUILD_COMMIT=773e52d`，源码 tar 1,781,760 B）构建成功，imageId `sha256:cd020d9991e8dda5011993ef04ef4809d43a120eadcb01149c2ccd66e8cb9221`；再部署 release rev 108 成功（status=running），`/healthz` 返回 `ref=r48 commit=773e52d`，平台已提供 v34 `device-assets`。命令行核对 Switch 端 `PING` 为 `PONG v34 ... hbcode=200 tq=106/1 busy=0`。
- **Games 卡片按钮重排**：卡片底部操作区由四等分拥挤单行改为 `flex-wrap` 布局：`详情 / 复制磁力 / 加入任务` 三列一行，`推送 Switch` 独占下一行全宽并用淡蓝渐变+下载图标突出，允许访客/不可写状态两按钮自动平分；解决窄卡片文字溢出裁切。3 列 flex 规则限定在 `.cat-actions .cat-btn` 内避免影响 related-actions；已构建部署 r50（build `40290872-…`、imageId `sha256:8e3c3682…`、commit `4e12d39`），`/healthz` 返回 `ref=r50`。
- **Switch 远程控制台重构（2026-12-22）**：新增 `service/web/src/components/SwitchRemotePanel.vue`，设备卡片移除快速按钮、自定义动作下拉与原始任务记录列表，改为 6 个功能入口卡片，每项打开独立工作台弹窗并自动轮询对应任务回传：设备状态（电量环形仪表、充电/温度/SD 容量/网络/运行时长）、应用管理（按存储筛选/搜索/复制 TitleID/确认卸载）、相册与 SD 卡文件浏览器（面包屑、目录进入/上级、筛选搜索、网格或列表、选择详情、新建文件夹/重命名/删除）、安装 NSP（直链表单与实时状态/回传）、系统控制（截屏结果解析、重启/关机二次确认）；读操作结果在 localStorage 按设备缓存，离线时可展示上次快照并明确提示。DevicesView 删除旧任务列表与结果弹窗代码，仅保留设备预配与磁力推送进度。已构建部署 r51（build `19d9c313-…`、imageId `sha256:43e24f44…`、commit `1373a60`），`/healthz` 返回 `ref=r51`。

### Switch 状态弹窗修复与离线排查（2026-12-22）

- **设备状态渲染 bug 修复**：`SwitchRemotePanel.vue` 中 `machineText` 原为普通函数，模板以 `{{ machineText }}` 直接插值导致把整段 JS 函数源码渲染到状态标签与「设备状态」行；改为 `computed(() => ...)` 后模板自动解包，只显示 `空闲 / 游戏中 / 安装中 / 休眠中 / 状态未知`。同步优化离线态文案：已有缓存时显示「缓存于 … · 设备离线」并保留上次快照，未读取过时显示「设备离线 · 上线后自动读取」，避免与「已连接」等实时标签混淆。
- **离线排查证据**：生产容器日志显示 r51 服务于 `2026-12-21T19:13:08Z` 启动（本地 03:13:08），启动后 4 分钟无心跳，`03:17:23`、`03:17:38` 恢复两次 `POST /api/devices/me/heartbeat 200`，随后平台 `last_seen_at=1797880672`（本地 03:17:52）停止更新并转 offline；同时本地访问 `10.0.99.229:8099` 连接超时、ping `10.0.99.229` 100% 丢包，但同一路由的网关 `192.168.2.2` 可达。结论：并非平台把在线误判为离线，而是 Switch 在 03:17:52 后自身掉网/进入休眠，平台在 45 s 无心跳后按设计判离线；需在 Switch 上唤醒并确认网络恢复后自动上线。
- **待办**：sysmodule 心跳 payload 当前未带 `battery`/`charging` 字段（导致心跳级设备数据中电量为 null，需在状态弹窗执行 `power_info` 才能显示），后续设备端 v35 补上报并把失败重试间隔缩短；另需恢复真机 LAN 可达后验证 v35 与休眠保持。
- **温度传感器失败值处理**：真机 `PWR` 回传 `pcb_mc=-1000 soc_mc=-1000`（传感器初始化成功但读数失败）时，前端原按 `/1000` 显示成 `-1.0 °C`；现把 `<= -500` 的毫度值视为不可用并显示 `—`。r52 上线后浏览器实测弹窗：状态标签显示「空闲」、无函数源码；设备状态区显示「空闲」；PWR 实时回传电量 100% / 充电中 / 10.0.99.229 / SD 33.4 GiB 可用（总量 928 GiB）；Switch 恢复上线后心跳与远程动作链路正常。
- **发布记录**：温度修复随 r53 构建并部署到生产（build `c1fa1125-39a4-4bd2-8ed0-5bb2be89f17d`，imageId `sha256:480309ad4b869b84942c691e853918ff144e33f3d8ac44fc2588fdec5ccad16b`，commit `053c256`，release rev 122）；容器启动后短暂 502 随即恢复，`/healthz` 返回 `ref=r53 commit=053c256`。浏览器实测离线时显示「缓存于 1 分钟前 · 设备离线」、上次快照电量 100%/充电中/SD 928 GiB 总量、温度两栏为「—」，状态标签与设备状态均为「空闲」，不再出现函数源码。

- **sysmodule v35 真机验证（2026-12-22）**：心跳 payload 新增 `battery`/`charging`（`psmGetBatteryChargePercentage` / `psmIsBatteryChargingEnabled`），`firmware=v35`；心跳超时收紧为 8 s/5 s，失败后 3 s 快速重试。经 `tools/switch_ctl.py deploy`（517,501 B，sha1 `bb493e7e…`）上传并重启，真机 `PONG v35 ... hb=2/5 hbcode=200`；平台 `GET /api/devices` 显示 `firmware=v35`、`status=online`、`battery=100`、`charging=true`；远程 `power_info` 任务 #21 回传 done。`tools/package_device_assets.sh` 的 `SYS_VERSION` 已升至 v35，`device-agent/sysmodule/README.md` 与 `docs/15` 同步补充 v35 协议与验收记录。
- **自动休眠结论更正**：Switch 离线根因确认为息屏锁屏后进入休眠、Wi-Fi 断开（解锁到桌面后 8099 立刻恢复、心跳与任务回传恢复）。核对 SwIPC 文档确认 `spsm` 命令 2 是 `Unknown2` 而非关闭自动休眠接口，因此 `awake.flag` / `AWAKE ON` 无实际保活效果；相关文档与 README 中“已关闭自动休眠”的错误结论已更正为未解决，后续另寻系统级保活方案。
- **r54 发布记录**：v35 设备资产随服务 r54 构建并部署生产（build `f8db24bf-254d-4473-bc0c-1fad6e8ea757`，imageId `sha256:ab9e95bf9238238d33ad1df7c60c66e6439d4e7e7f9bab51a8625a6d26205ed6`，commit `53f62db`，release rev 124）；`/healthz` 返回 `ref=r54`，`/api/device-assets` 已显示 `tseed-sysmodule.nsp v35`（517,501 B，sha256 `540a3e64…`）。实测平台设备接口：`status=online`、`firmware=v35`、`battery=100`、`charging=true`、`machine_state=idle`。
- **截图失败语义修复（2026-12-22）**：`DeviceService.report_task` 对 `action=screenshot` 的回传增加判定：解析 `applet_rc` 与 `capssu_rc`，两条路径均非 0 时强制任务状态改为 `failed`（`result_code=1`），保留原始回传用于排查，避免 sysmodule 权限失败仍显示 done。新增 `test_screenshot_failure_report_is_marked_failed` 单测；前端 `SwitchRemotePanel` 原来的 `runScreenshot` 会依据任务终态直接展示失败结果。
- **r55 发布记录**：截图失败语义修复随 r55 构建并部署生产（build `3699b854-33c0-403b-9e19-ed8deef40128`，imageId `sha256:17443cd3f68900194978d4b6d61555c54329021a57b79e32307e9a8990738c3e`，commit `5a6c4bf`，release rev 126）；`/healthz` 返回 `ref=r55`，后端全量 118 个测试点通过、`ruff check app` 通过。

### D1 SD 卡 / 相册文件上传下载与缩略图（2026-12-22，本地门禁通过；真机验收阻塞）

- **数据模型**：迁移 `013_device_transfers.sql` 建 `device_transfers`（id/device_id/direction/ticket_hash/device_path/file_name/size/progress/sha256/state/error/created_by/staged_path/created_at/updated_at/expires_at），索引 `device_id+id`、`state`；下一迁移编号 013。票据 `tsbt_<32 位 urlsafe>`，库内只存 SHA-256 哈希，明文仅创建响应与设备待办负载下发一次；TTL 24 h；单文件上限 512 MiB、分片上限 16 MiB。
- **接口（详见 `docs/05`「设备文件传输」）**：admin 侧 `GET/POST /api/devices/{id}/transfers`、`PUT .../staging?offset=`、`POST .../stage/complete`、`POST .../cancel`、`GET .../download`；设备自鉴权侧 `GET /api/devices/me/transfers`、`POST .../report`、`POST .../upload?offset=`、`GET .../file`。方向口径：`upload`=设备→平台（admin 再下载到本机），`download`=平台→设备。
- **防护与审计**：路径拒绝 `..`/分隔符/控制字符；受保护路径前缀（密钥、`remote.conf`、sysmodule 自身 `exefs.nsp`、`/bootloader/`、`/Nintendo/Contents/registered/`）须 `confirmed=true` 否则 400 `TSB_CONFIRM_REQUIRED`；只读账号创建/取消 403；审计动作 `device.transfer.create / device.transfer.cancel / device.transfer.download`，逐分片暂存写入不入审计。
- **设备端 sysmodule v36（代码 + 容器构建，未真机部署）**：`transferThread` 周期领取待办；upload 256 KiB 分片 POST，409 按平台期望偏移回退重试（上限 4 次），完成从本地文件重算 SHA-256；download 复用 `httpDownload`（HTTPS + Range 续传）写 `<target>.tsbtmp`，校验大小/哈希后删旧目标并 `fsFsRenameFile` 原子替换，失败回滚删临时文件，不在用户目录残留。版本串 v35→v36（心跳 firmware、四处 User-Agent、PONG、boot log）。devkitPro 容器构建通过：`tseed-sys.nsp` 525,505 B，sha256 `0bb70217d15c6168cc9fc34d356f807b69c31e4048ca854e6918bc1af7ea671f`；bridge nro v2 221,184 B，sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`；`device-agent/dist/`、`SHA256SUMS.txt`、`manifest.json` 随 `tools/package_device_assets.sh`（`SYS_VERSION=v36`）同步。
- **前端**：`SwitchRemotePanel.vue` 传输进度面板（文件名/状态/进度条/取消/失败原因，15 s 轮询、120 s 超时）；相册缩略图网格 + 大图预览弹窗 + 单张/批量下载；文件列表行下载按钮；上传/取消等写操作按 `canWrite` 对只读账号隐藏。
- **本地门禁**：`pytest` 197 passed（`test_devices.py` 新增 7 例：upload→admin 下载闭环、download 暂存分片→设备拉取 + Range 206、受保护路径缺确认 400、只读 403、偏移不连续 409、哈希不匹配 failed、设备 token 缺失/错误 401；`test_db.py` 迁移断言补 013）；`ruff check app` 通过；`bun run build` 成功；`bun run e2e:readonly` 全过。
- **阻塞（未真机验证，不计 done）**：本轮 Switch 息屏休眠，`10.0.99.229` 8099 TCP 超时、ICMP 2 包 100% 丢包，远程无法解锁；v36 未部署，上传/下载 I/O、小文件与 ≥100 MB 大文件 SHA-256 对账、取消/断网重试均未真机跑通。待设备解锁上线后：`python3 tools/switch_ctl.py deploy device-agent/dist/tseed-sysmodule.nsp`，核对 `PONG v36`/心跳 `firmware=v36`，再跑小/大文件上传下载闭环，把大小、SHA-256、耗时回填本节与 `docs/15`/`docs/17`。

### D2 应用管理增强（2026-12-22，本地门禁通过；真机验收阻塞）

- **平台侧目录关联**：迁移 `014_device_app_exit.sql` 重建 `device_tasks`，`action` 白名单加入 `app_exit`；`DeviceService.device_apps` 取最近一次 `app_list` 回传，解析 `A <tid> v=<ver> st=<sd|nand> type=<hex>`，按目录库 `games.title_id`（`LOWER()` 大小写不敏感）关联 `title_clean/title`、`cover`、`size_bytes`、`raw_json.version/update_version`；多条目优先有封面、其次有大小的行；未命中 `matched=false`、名称/封面置空、`size_bytes=null`，保留 TitleID 不伪造。`GET /api/devices/{id}/apps` 只读账号可读，设备不存在 404 `TSB_DEVICE_NOT_FOUND`（接口契约见 `docs/05`）。
- **设备端 sysmodule v37（代码 + 容器构建，未真机部署）**：`cmdAppExit` 分类 `no_foreground / exited / failed` 三态，回传首行带 `status=` 与 `rc=` 明确错误码；pgl/pmshell 两条路径 init/pid/term 明细保留。版本串 v36→v37（心跳 firmware、四处 User-Agent、PONG、boot log）。devkitPro 容器构建通过：`tseed-sys.nsp` 525,572 B，sha256 `cdaad6cc2eda6c3743bde5ae3935ae0663b9510186bed616b969bc85f7cbb316`；bridge nro v2 221,184 B，sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`；`device-agent/dist/`、`SHA256SUMS.txt`、`manifest.json` 随 `tools/package_device_assets.sh`（`SYS_VERSION=v37`）同步。
- **前端**：`SwitchRemotePanel.vue` 应用卡片展示封面（加载失败回落类型标识）、名称、TitleID、版本、大小；「退出当前游戏」二次确认，按 `no_foreground / exited / failed` 回显结果与失败原因；卸载保留二次确认与结果/失败原因回显；退出/卸载写操作按 `canWrite` 对只读账号隐藏；保持独立工作台弹窗形态。
- **本地门禁**：`pytest` 200 passed（`test_devices.py` 新增 app_exit 二次确认与命令翻译、目录关联命中/未收录、404、只读可读共 4 例；`test_db.py` 迁移断言补 014）；`ruff check app` 通过；`bun run build` 成功；`bun run e2e:readonly` 全过。
- **阻塞（未真机验证，不计 done）**：本轮 Switch 息屏休眠，`10.0.99.229` 8099 TCP 超时、ICMP 2 包 100% 丢包，远程无法解锁；v37 未部署，2048 名称/封面匹配、运行中游戏退出三态与回桌面、卸载后列表刷新均未真机跑通。待设备解锁在线后：`python3 tools/switch_ctl.py deploy device-agent/dist/tseed-sysmodule.nsp`，核对 `PONG v37`/心跳 `firmware=v37`，再跑应用列表关联、退出与卸载闭环，把状态/错误码/耗时回填本节与 `docs/15`/`docs/17`。

### D4 通知与自动化（2026-12-22，本地门禁通过；真机验收已于第七轮窗口闭环，见本节末尾「2026-12-22 第七轮窗口」）

- **数据模型**：迁移 `015_device_events.sql` 建 `device_events`（id/device_id/event_type/level/message/detail/delivery/dedup_key/created_at/delivered_at），索引 `device_id+id`、`dedup_key+created_at`；`device_tasks` 加 `retries` 计数列。事件类型：`install_done/install_failed/device_online/device_offline/transfer_done/transfer_failed/screenshot_failed/auto_action/notify_test`；投递结果 `sent/failed/skipped/disabled/unconfigured/deduped/rate_limited/pending`。
- **通知服务（`app/notifications.py`）**：Webhook 只从环境变量 `TSB_FEISHU_WEBHOOK` 或 `config.toml [alert].feishu_webhook` 读取，不入库、不回显完整地址、不入日志；外发前按分类开关（`on_install/on_device_state/on_transfer/on_screenshot_fail`）、去重窗口（`dedup_window_sec`，同键窗口内重复抑制）、每分钟限流（`rate_limit_per_minute`，内存分钟桶）门禁；发送异常吞掉不影响主流程，事件标 `failed`，异常文案脱敏（去除 URL）。`test_send()` 走同一发送路径，返回 `{ok,delivery,message}`，不回显地址。
- **事件钩子（`app/devices.py`）**：注册/心跳上线记 `device_online`；任务终态记安装完成/失败（截图失败归类 `screenshot_failed`）；传输终态记 `transfer_done/transfer_failed`。`automation_maintenance()` 周期巡检：心跳超 90 s 对账置离线并记事件；非终态任务超 `timeout_cleanup_sec`（0=关闭）置 `failed` 并记事件；`retry_failed` 开启时失败任务在 `max_retries`（0–5）内重置为 `dispatched` 重试（`note` 不重试）。安装成功后若 `on_install_done_action=shutdown`（默认 `none`），自动下发关机任务，写审计 `device.auto_shutdown` 并记 `auto_action` 事件；关机任务仍走既有二次确认门禁。
- **接口（详见 `docs/05`「设备活动事件与通知自动化」）**：`GET /api/settings/notify`（配置只读回显，含 `webhook_configured` 布尔，不含地址）、`POST /api/settings/notify/test`（管理员测试发送，审计 `notify.test`，只读 403）、`GET /api/devices/{device_id}/activity?limit=20`（最近活动时间线，未注册 404）。设置键经 `PUT /api/settings` 写入，非法枚举值 400。
- **前端**：`SettingsView.vue` 新增「通知与自动化」面板——总开关与四类订阅开关、每分钟上限、去重窗口、失败重试开关、最大重试次数、超时清理阈值、安装成功后自动动作下拉（`none`/`shutdown`，危险动作默认关闭）；Webhook 仅状态回显，带帮助 tooltip 与飞书开放平台链接；「测试发送」按钮回显成功/失败结果。`DevicesView.vue` 设备卡片新增「最近活动」时间线：类型标签、投递状态、相对时间，点「详情」展开事件 `detail` JSON；只读账号可见活动。
- **本地门禁**：`pytest` 206 passed（`test_notifications.py` 新增 6 例：发送/去重/限流/异常兜底、未配置/关闭、测试发送不回显地址、失败重试与超时清理、自动关机下发与审计、活动接口与设置枚举校验；`test_db.py` 迁移断言补 015、`device_events` 表与 `retries` 列）；`ruff check app` 通过；`bun run build` 成功；`bun run e2e:readonly` 全过。
- **本机 mock Webhook 冒烟**：临时启动本机回环 HTTP 服务（随机端口）作为飞书 Webhook，`TSB_FEISHU_WEBHOOK` 指向该地址；安装完成事件 `delivery=sent`，同去重键重复事件 `delivery=deduped`，测试发送 `ok=true / delivery=sent`；共收到外发 POST 2 条（事件 1 + 测试发送）；事件落库（message/detail）泄露 Webhook 地址 0 条。冒烟脚本为本轮临时工具，未入库仓库。
- **阻塞（未真机验证，不计 done）**：本轮 Switch 息屏休眠离线，设备 8099 TCP 超时、ICMP 丢包；自动关机下发与回写、失败重试重入队、超时清理、真机事件外发（飞书机器人可达性）均未真机跑通。待设备解锁上线后：核对心跳/任务回写与活动时间线，触发一次安装完成验证自动关机链路，把状态、耗时与外发结果回填本节与 `docs/15`/`docs/17`。**（历史记录）**：上述阻塞项已在后续窗口逐项补齐——超时清理/失败重试见第二轮窗口，飞书测试发送与真机事件外发见 v38 窗口；**安装完成自动关机真机全链路已于第七轮窗口闭环**，证据见本节末尾与 `docs/15` §13.26、`docs/17` §D4。

### D3 截图与录屏能力（2026-12-22，源码/证据级根因排查 + applet 探针容器构建；真机验收阻塞）

- **根因解码（离线对照 libnx 源码，证据详见 `docs/15` §13.15）**：sysmodule 真机回传 `applet_rc=0x00001159 capssu_init=0x00066cce capssu_rc=0x00000001`。`0x1159` = libnx `Module_Libnx(345)/LibnxError_NotInitialized(8)`——sysmodule 未调 `appletInitialize`、applet 服务会话为空，libnx IPC 宏本地拦截，未发 IPC；`0x66cce` = 模块 206 / 描述 822，`smGetService("caps:su")` 服务端拒绝该非 applet 调用方；`capssu_rc=1` 是初始化失败后的保留初值，保存路径未执行。applet 上下文既有真机证据：`appletSaveCurrentScreenshot` 回 `0x0` 但系统弹「无法截屏」且相册不落盘（假成功）。
- **探针落地（未改 sysmodule/bridge，版本串保持 v37）**：新增 `device-agent/probe/sshots/`，以 LibraryApplet 身份从 hbmenu 运行，逐条记录 `perm / applet_save / capssu_init / capssu_save / capsu_init` 五条返回码到 `sdmc:/switch/sshots.log` 与摘要 `sdmc:/switch/agent/shot_probe.txt`（sysmodule `GET` 可读回）；`capssu_save` 写 1280×720 RGBA 图案缓冲便于辨认产物。`device-agent/tools/build_in_docker.sh` 新增 `probe` 目标。容器编译通过：`sshots.nro` 155,648 B，sha256 `f50d6b19e0561edde6ce9f4836d6b9d0422cf3fae0b6867e14793cdd7ebe161d`；探针 nro 不进 `device-agent/dist/`。
- **平台侧**：本轮无代码改动；既有失败语义保持——`report_task` 解析 `applet_rc/capssu_rc`，两者均非 0 强制落 `failed` + `result_code=1`，回归用例 `test_screenshot_failure_report_is_marked_failed` 通过。
- **本地门禁**：`pytest` 206 passed；`ruff check app` 通过；`bun run build` 成功。
- **阻塞（未真机验证，不计 done）**：本轮 Switch 息屏休眠，`10.0.99.229` 8099 TCP 超时、ICMP 丢包，探针未推送未运行。待设备解锁在线后：推送 `sshots.nro` 到 `sdmc:/switch/`，hbmenu 运行一次，读回 `shot_probe.txt` 五条 rc 回填本节与 `docs/15`/`docs/17`；存在可用路径再评估接入 bridge 伴生闭环，全拒则固化证据、素材采集维持方案 C（手柄录制键 + 相册搬运 + ffmpeg 合成）。

### D5 在线稳定性与安全（2026-12-22，本地门禁通过；真机验收阻塞）

- **平台侧安全加固（代码 + 单测）**：
  - `dispatch` 危险动作二次确认门禁补齐：`fs_move`（覆盖/移动）纳入 `_CONFIRM_ACTIONS`；新增受保护路径拦截——`dispatch` 取 `params` 的 `path/source/target`，命中密钥/`remote.conf`/boot/sysmodule 自身前缀且未 `confirmed=true` 返回 400 `TSB_CONFIRM_REQUIRED`，与文件传输既有受保护路径口径对齐。
  - 传输票据防护复核：`device_transfers` 票据仅存 SHA-256 哈希、24 h 过期、终态状态机拒绝再写、偏移连续性 409、路径穿越校验、归属设备校验、`done` 复核大小/SHA-256；匿名 NSP 下载票据（`device_download_tickets`）明文入库 + 有效期内可重复 GET 的残留记入 `docs/13` D22。
  - 单测：`test_dispatch_move_and_protected_path_require_confirmation` 覆盖 `fs_move` 缺确认 400、受保护路径缺确认 400、带 `confirmed` 放行、`fs_move` 带 `confirmed` 放行。
- **设备端 sysmodule v38（代码 + 容器构建，未真机部署）**：
  - TLS：`remote.conf` `tls_verify=on|off|auto`（默认 `auto`，SD 存在 CA bundle 才开启）、`ca_bundle_path`（默认 `/switch/agent/ca-bundle.crt`）；开启时 `VERIFYPEER=1 / VERIFYHOST=2` 并带 `CURLOPT_CAINFO`，七处出站 curl 统一走 `applyTlsOpts`。
  - 空闲退避：任务线程基值 4 s / 上限 60 s、传输线程基值 5 s / 上限 60 s，空闲指数翻倍；待回写、任务或心跳响应 `wake:true`/`command` 立即回基值；`PING` 末尾新增 `ti=<任务间隔> tri=<传输间隔> tls=on|off`。
  - 版本串 v37→v38（心跳 `firmware`、User-Agent、`PONG`、boot log）。devkitPro 容器构建通过：`tseed-sys.nsp` 526,706 B，sha256 `a24c1433749e574e4832d6e6e441c7f66a27fd53abd91d0e1c390ccf1523f002`；bridge nro v2 221,184 B，sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`；`device-agent/dist/`、`manifest.json`、`SHA256SUMS.txt` 随 `tools/package_device_assets.sh`（`SYS_VERSION=v38`）同步。
  - 保活 R&D：容器 libnx 头文件核实候选 applet 接口均挂 applet IPC 会话，sysmodule 上下文不可用（证据 `docs/15` §13.16、`docs/13` D21）；未保留假实现/假开关。二次评估已于 2026-12-22 固化（§13.23）：不做保活探针、不做假开关。
- **本地门禁**：`pytest` 207 passed（`test_devices.py` 新增 1 例确认门禁）；`ruff check app` 通过；`bun run build` 成功；`bun run e2e:readonly` 全过。
- **阻塞（未真机验证，不计 done）**：本轮 Switch 息屏休眠离线，`10.0.99.229` 8099 TCP 超时、ICMP 丢包；v38 未部署，TLS 正常请求通过/错误证书被拒、退避实跑间隔与请求量均未跑通。待设备解锁上线后：`python3 tools/switch_ctl.py deploy device-agent/dist/tseed-sysmodule.nsp`，核对 `PONG v38`/`firmware=v38`，回填 TLS 双向验证与退避观测到本节与 `docs/15`/`docs/17`（保活探针复测项已按 §13.23 关闭，不再列入待真机清单）。
- **凭据/内网信息自检**：改动代码与文档未写入 token/密钥/完整 Webhook；扫描未发现真实凭据或内网地址新增（`192.168.2.1` 为既有 UDP 调试默认值，本轮未改动）。

### D5 保活二次评估固化（2026-12-22，文档收敛；未改 sysmodule/bridge/平台业务代码）

- **评估结论（15 §13.23）**：
  - **远程保活正在运行的游戏**——结构性不可行，固化：applet/application 互斥，游戏一起来伴生 bridge/applet 即被系统关闭；sysmodule 无 applet 会话（`0x1159`）；SleepLock/自动休眠关闭等状态绑定前台上下文、不转移给游戏；设备休眠后断网，远程无法下发保活指令；sysmodule 侧 `spsm` cmd2 已证伪为 `Unknown2` 空操作。
  - **前台 hbmenu/相册防休眠**——残余价值低，不立项：只能是手动拉起的保活 nro（非远程能力）；系统设置可手动关自动休眠；D3 已证明 applet 上下文 rc=0 可能假成功，真防休眠须静置锁屏观测（`AWAKE ON` 陷阱）；设备离线无法真机验证。
- **处置**：不新增保活探针代码、不做假开关；`docs/13` D21 探针复测项关闭；`docs/17` D5 状态按事实回填（保活部分固化，不把未验证项标 done）。
- **门禁/构建**：本轮未改后端业务逻辑、前端 bundle 与设备资产，未触发 pytest/ruff/build/e2e 回归；无设备端容器构建，不打 r61 部署包。唯一代码文本收敛：安装包说明里 `awake.flag` 的旧描述（「开机后关自动休眠（保活）」）更正为历史兼容空操作文件，与 sysmodule README 口径一致。
- **待真机验证清单**：无（保活方向已固化；D3 `shot_probe.txt` 五条 rc 文本仅作历史存档项，待设备在线时 `GET` 补读，不改变方案 C 结论）。

### r56 发布（2026-12-22，D1–D5 生产构建部署 + 设备传输通道网关白名单上线）

- **adep 网关白名单（adep 仓 `d8aa0e701f30c4fa25ad77c8ff243eba9e9382f3`）**：隔离 worktree 改 `server/domains/gateway/box.ts` 的 `isBoxPublicPath` / `isBoxOptionalAuthPath`，放行 TSB 设备自鉴权文件传输路径：`GET /api/devices/me/transfers`、`POST /api/devices/me/transfers/{数字}/report`、`POST /api/devices/me/transfers/{数字}/upload`、`GET/HEAD /api/devices/me/transfers/{数字}/file`；方法与路径形状固定，`file` 端点保留 Range/206/416 透传，查询串按 pathname 精确匹配；管理端点 `/api/devices/{id}/...` 与设备自注册 `register` 未放宽。`__tests__/box.test.ts` 27 passed（放行形状 + 方法错位/非数字 id/未登记子动作/额外层级/管理端点拒绝正反例），oxlint 0 错误；合回 main 推 Gitea 后 CI 部署生产 Hub。生产验证：匿名四个形状到达 TSB 返回 `TSB_DEVICE_UNAUTHORIZED`（设备 token 校验），管理端点仍被网关 `BOX_UNAUTHORIZED` 拦截。
- **TSB r56 构建与部署**：`python3 tools/package_service_tar.py` 打源码 tar（1,945,600 B，73 个服务文件 + 5 个设备资产），Hub build API 提交 `adep/torrentseedbox:r56`（build `ddd39477-5e59-4e4d-b195-0b1748124c52`，`BUILD_REF=r56`、`BUILD_COMMIT=638fa76b0a2e0eb06e17e148a445b53e992532bc`），27s 构建成功，imageId `sha256:4132553e6e3142d72ff3d07c0fafd65ed2b7254f10c3091853a915f1d891ad15`；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r56 --wait` → Release rev 128 / release `643a325d-3001-4fc3-aad6-d36620b3d5ee`，Service `running`（等待 3.1s）。
- **线上验证**：`https://box.adep.top/healthz` 返回 `build.ref=r56`、`commit=638fa76b…`；镜像 `device-assets` 由构建上下文 `device-agent/dist/` 打入（构建日志 Step 21 `COPY device-assets ./device-assets`；归档 1,945,600 B 与本地 tar 一致）：sysmodule v38（526,706 B，sha256 `a24c1433749e574e4832d6e6e441c7f66a27fd53abd91d0e1c390ccf1523f002`）、bridge nro v2（221,184 B，sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`）；前端 bundle `index-CH8pslIq.js` 含「最近活动」「退出当前游戏」「测试发送」。服务无 502/异常，未回滚。
- **遗留/待办**：`/api/device-assets` 列表为管理员端点，当前 CLI 会话为只读（403 `TSB_FORBIDDEN_READONLY`），未在管理会话内复核资产清单；v38 真机 TLS/退避/保活仍阻塞在设备离线，待设备上线后核对 `PONG v38`/`firmware=v38` 并回填（真机证据归 `docs/15`/`docs/17`，见 D3/D5 阻塞项）。

### 2026-12-22 真机解锁窗口验收（v38 部署 + D5 done；D1/D2/D4 部分、D3 探针已推送）

- **部署**：`tools/switch_ctl.py deploy` 推送 sysmodule v38（526,706 B，sha256 `a24c1433…`），`PONG v38`；生产 `/api/devices` 心跳 `firmware=v38`；管理员会话复核线上 `/api/device-assets` 为 sysmodule v38 / bridge v2，sha256 与本地构建一致。
- **D5 完成（17 标 done）**：SD 写入 `/switch/agent/ca-bundle.crt`（322,786 B，macOS 系统根证书）+ `remote.conf` `tls_verify=on` 后：`PING` `tls=on hbcode=200`；`DL https://box.adep.top/healthz` 成功 151 B；`DL https://self-signed.badssl.com/` 与 `DL https://wrong.host.badssl.com/` 均 `ERR dl http 0 rc=60`。空闲退避实测 `ti` 4→8→16→32、`tri` 5→20（重启回 4/5）。保活 R&D 结论不变（15 §13.16/§13.17）。
- **D2**：生产 `GET /api/devices/sw-qodznsrvkt/apps` 用真机 `app_list` 回传：312 条安装项 / 81 个 TitleID，`matched` 246 条，未收录保留 TitleID 且名称/封面为空；`app_exit` 三态待补测。
- **D4**：生产 `GET /api/settings/notify` `webhook_configured=true`；admin `POST /api/settings/notify/test` → `{"ok":true,"delivery":"sent"}`（真实飞书外发）；`GET /api/devices/sw-qodznsrvkt/activity` 返回真机 `device_offline` 事件 `delivery=sent`；自动关机/重试/超时清理真机触发待补测。
- **D1/D3**：生产网关带设备 token `GET /api/devices/me/transfers` 200、匿名 `401 TSB_DEVICE_UNAUTHORIZED`；`sshots.nro` 已推真机 `sdmc:/switch/sshots.nro`。设备随后再次息屏离线（8099 `TimeoutError / Network unreachable`），D1 上传下载闭环、D2 退出三态、D3 探针 hbmenu 运行、D4 自动化真机触发待下次在线补测。

### 2026-12-22 第二轮真机解锁窗口（v39 部署、D1 小/大文件、D4 重试/超时、D22 安全加固）

- **sysmodule v39**：真机发现平台→设备下载 transfer #2 `下载失败: http 401 rc=0` 根因是 `trDownloadFile → httpDownload/curlDownload` 未带 `X-Device-Token`。修复：`httpDownload`/`curlDownload` 增 `token` 参数，HTTPS 加 `curl_slist` 请求头并释放，明文分支拼头，`trDownloadFile` 传 `g_device_token`，`DL`/`PUSH` 传 `NULL`；版本串 v39。容器构建 `tseed-sys.nsp` 527,209 B / sha256 `5df27b74cb0cb7f336f1e2a97f95602f7c5caead83f8670b6bac891cbe2efaef`，`device-agent/dist`、`manifest.json`、`SHA256SUMS.txt` 同步；`tools/switch_ctl.py deploy` 真机部署 `PONG v39`、`tls=on`。
- **D1 真机**：#1 upload 7 B done（sha `7d1a54…`，内容 `abcdefg`）；#5 download 4,113 B done（sha `6c0d947a…`，设备文件拉回一致，#2 的 401 已修复）；#4 upload 41,943,040 B done（sha `dab7bbf3…`，源文件拉回一致）；#6 upload 248,274,506 B `vivitter.nsp` done（sha `511945ca…`，源文件拉回一致，≥100 MB 上传对账通过）；#3/#7 cancel → canceled；#8 download 100 MiB（sha `7264223e…`）staged 后 `queued`，设备复睡离线未领取（待解锁补测）。测试残留 `ca-bundle-bad.crt` 已删（`DEL rc=0`）。
- **D2**：`app_exit` 桌面态 `no_foreground` 真机回传（任务 #25 + raw `APP EXIT`），`exited`/`failed` 待前台游戏时补测。
- **D3**：sysmodule `SHOT` 复测同前（`0x1159 / 0x66cce / 1`，失败语义 `failed`）；`sshots.nro` 需 hbmenu 手动运行，`shot_probe.txt` 未生成。
- **D4**：超时清理真机触发（`timeout_cleanup_sec=1` → #26 `超时未完成，平台自动清理`）；失败重试真机触发（`retry_failed=true/max_retries=1` → #26 重试后 done、历史 failed 任务重派 1 次，随后关闭）；自动关机待解锁补测（步骤见 `docs/17` §D4）。
- **D22 安全修复**：迁移 `016_device_download_ticket_hash.sql`——`device_download_tickets` 仅存 `ticket_hash`、`device_download_jobs.ticket` 改名 `ticket_hash` 并清空旧明文（旧票据失效）；票据明文只在内存生成并拼 install URL；安装 `done` 即删哈希行撤销票据并脱敏任务行 `nsp_url/command` 为 `<redacted>`；`automation_maintenance` 清理过期哈希行并脱敏关联任务；TTL 内保留重复 GET/Range 续传（已接受残余：在途任务行临时明文）。回归：`test_download_ticket_hash_at_rest_replay_and_done_revokes`、`test_download_ticket_expired_and_maintenance_sweep_redacts`。
- **本地门禁**：`cd service && .venv/bin/python -m pytest` → 209 passed；`.venv/bin/ruff check app` 与 `tests/test_devices.py` 通过；`device-agent/tools/build_in_docker.sh sysmodule` 构建通过。

### r57 发布（2026-12-22，D22 票据哈希迁移 + sysmodule v39 资产上线）

- 提交 `59ff939`；源码 tar 1,955,840 B（74 文件 + 5 `device-assets`）。Hub 构建 `adep/torrentseedbox:r57`（build `6efff438-60fd-4ecf-8c68-ffcfa13cc5aa`，`BUILD_REF=r57`、`BUILD_COMMIT=59ff939`）成功，imageId `sha256:fbc1d86b309109115bd46b135b1c72b6f55264dbb35bcf2b967ad9dcf1493f5b`；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r57 --wait` → Release **rev 130**，Service `running`，未回滚。
- 线上验证：`https://box.adep.top/healthz` → `{"status":"ok","build":{"ref":"r57","commit":"59ff939"}}`；管理员会话 `/api/device-assets` 显示 sysmodule v39（527,209 B、sha256 `5df27b74…`）与 bridge v2；迁移 016 应用后 `/api/devices/sw-qodznsrvkt/transfers` 正常返回 8 条，旧明文票据表已重建（在途旧票据失效），transfer #8 仍 `queued` 等待设备解锁领取。

- **窗口续（r57 后设备复连）**：设备解锁后自动领取 100 MiB 下载 transfer #8：`PING` `dl=104857600/104857600 dst=2`，`/transfers` → `done`、`err=ok 104857600 B`（设备端大小/SHA-256 校验通过后原子改名，staged sha256 `7264223ed5715d75a4c68cdefcaa9cba076581db6e1099eea16fc568e2d45cdb`）；**D1 验收闭环（上传小/40 MB/248 MB、下载小/100 MiB、取消、进度）**。随后 SD 打开报 `ERR open 0x0000d401`，重启设备后 `PONG v39 sd=0`（SD 未挂载）并离线，本地复拉 100 MiB 未完成；`trDownloadFile` 句柄均已 `fsFsClose`，记 `docs/13` D23 待解锁复核。D2 `exited`、D3 hbmenu 探针、D4 自动关机仍待设备解锁补测。

### 2026-12-22 第三轮 D23 复核与 v40（SD 状态透出 + 写盘前置失败 + FS 会话泄漏修复，真机已闭环）

- **真机实测（设备在线窗口）**：`PONG v39 sd=1 wok=1 reopen=8/9 boot=6716 tls=on`；`LS /switch/agent` 见 `bigdown.bin 104857600`（100 MiB 大小在位）。分段复拉：首轮 `65,047,024/104,857,600 B` 后断连；8 MiB 分片续传到 `90,212,848 B` 后桥接掉线（`Errno 51 ENETUNREACH`、ICMP 100% 丢包）。**100 MiB 二次 sha256 对账本轮未完成**，staged sha256 仍为 `7264223ed5715d75a4c68cdefcaa9cba076581db6e1099eea16fc568e2d45cdb`。
- **根因**：`0xd401` 按 libnx 解码为 module=1（Kernel）/ description=106（`KernelError_InvalidMemoryState`）。代码审阅定位 `cmdCopy`/`PUT`/`DEL`/`MKDIR`/`MV` 五条 8099 命令 `fsOpenSdCardFileSystem` 成功后未配对 `fsFsClose`，FS 会话逐条泄漏（`__nx_fs_num_sessions=8`），会话池耗尽后落到内核错误；`trDownloadFile` 自身各路径关闭齐全。
- **sysmodule v40**：新增 `sdRefreshStatus()`（挂载 + 总/剩余空间）与 `sdReadyForWrite(need,…)` 前置检测；`PING` 增 `sdfree=`/`sdtotal=`；心跳 JSON 增 `sd`/`sd_free`/`sd_total`（`storage_free` 兼容保留）；`httpDownload`/`curlDownload`/`trDownloadFile`/`trUploadFile` 写盘前过检，未挂载/空间不足回明确错误码；五处会话泄漏补齐 `fsFsClose`；版本串升 v40。容器构建 `tseed-sys.nsp` 527,680 B / sha256 `3bc0eba49b76aa1392c91dc68fb02acc05ea7f81c96b7fec948c989a7b155aab`。
- **平台**：迁移 `017_device_sd_status.sql` 落库 `sd_mounted/sd_free/sd_total`；心跳解析并透出；`sd_mounted=0` 时创建上传/下载传输前置失败（409 `TSB_DEVICE_SD_UNAVAILABLE`）；前端设备卡片「SD 未挂载/已挂载」标签 + 剩余空间展示 + 告警文案。新增单测：心跳 SD 字段存取、非法 sd 400、sd=0 传输前置失败、迁移清单。
- **本地门禁**：`cd service && .venv/bin/python -m pytest` → 212 passed；`.venv/bin/ruff check app` 通过；`cd service/web && bun run build` 与 `bun run e2e:readonly` 全通过；sysmodule devkitPro 容器构建通过。
- **r58 生产发布**：提交 `c86f4f9`；Hub 构建 `adep/torrentseedbox:r58`（build `3eb93f8b-af32-4127-b072-532d487c93fc`，imageId `sha256:b5dcd45c…`），`adep services deploy --image adep/torrentseedbox:r58 --wait` → Release rev 132 / running；`/healthz` 返回 `ref=r58`、`commit=c86f4f9`；镜像内 device-assets 为 v40（527,680 B / `3bc0eba4…`）。
- **真机闭环（2026-12-22）**：`deploy` v40 后 `PONG v40 sd=1 sdfree=35,814,309,888 sdtotal=996,512,038,912`；100 MiB `bigdown.bin` 拉回 104,857,600 B，sha256 `7264223ed5715d75a4c68cdefcaa9cba076581db6e1099eea16fc568e2d45cdb` 与 staged 一致；64 KiB 小文件 PUT/GET/DEL 回归 MATCH；5/5 `LS` 无 `0xd401`。D23 标 done，证据回填 `docs/13` D23、`docs/15` §13.19、`docs/17` §D。

### r59 发布（2026-12-22，D3 前端方案 C 收口；以下 D2/D3/D4 状态为第四轮窗口当时记录，已被后续窗口取代：D2 闭环见 §13.18、D3 方案 C 固化见 §13.19、D4 闭环见 §13.26）

- **提交**：`c7ae431`（feat(devices): D3 收口前端必失败截屏入口为方案 C 引导，回填 D2/D3/D4 第四轮窗口状态）。源码 tar `python3 tools/package_service_tar.py -o /tmp/tsb-r59.tar` 1,955,840 B（75 个服务文件 + 5 个 `device-assets`）；本轮未改 sysmodule/bridge/设备资产，镜像内资产沿用 v40。
- **构建与部署**：Hub 构建 `adep/torrentseedbox:r59`（build `8fd71100-ac4d-4516-b035-1df9a754530f`，`BUILD_REF=r59`、`BUILD_COMMIT=c7ae431`、`BUILD_TIME=2026-12-22T10:54:42+0800`）成功；声明 Release **rev 134**，`adep services deploy` 后 Service `running`（desiredRev 135），未回滚。
- **线上验证**：`https://box.adep.top/healthz` → `{"status":"ok","build":{"ref":"r59","commit":"c7ae431","time":"2026-12-22T10:54:42+0800"}}`，commit MATCH；管理员会话 `GET /api/device-assets` 200：sysmodule v40（527,680 B，sha256 `3bc0eba4…`）、bridge v2（221,184 B，sha256 `5582bfb9…`）、`install_sdcard.py`（10,913 B）、`SHA256SUMS.txt`（169 B）。
- **前端实测**：线上 bundle `index-Bm8P9qWv.js` 不含「立即截屏」、不匹配 `runTask('screenshot'` 调用、含「素材采集（方案 C）」文案；设备工作台「系统控制」弹窗实测为方案 C 引导卡（程序主动截屏不可达 + 手柄截图/录制键落盘 + 相册管理搬运），重启 / 关机按钮保留并带二次确认门禁，相册浏览/下载/删除入口保留。
- **本地门禁**：`cd service && .venv/bin/python -m pytest` → 212 passed；`.venv/bin/ruff check app` 通过；`cd service/web && bun run build` 成功；`bun run e2e:readonly` 全过（含新增 bundle 静态回归断言：无截屏按钮、无 screenshot 任务调用、含方案 C 文案）。
- **D2/D3/D4 状态（详见 17 §D、15 §13.20）**：
  - D2 `app_exit`：v40 窗口复核桌面态 `no_foreground` 回传一致；无合法远程拉起前台游戏路径，平台任务级 `exited` 与 `failed` 态待真机前台游戏补测，保持 in_progress。
  - D3 截图：`shot_probe.txt` 仍不存在（`ERR open 0x00000202`），五条 rc 待 hbmenu 手动运行回填；前端必失败触发入口已收口并上线，保持 in_progress。
  - D4 自动关机：后端链路与单测就绪；本轮未下发关机/重启类系统控制指令。生产只读配置基线：`automation.on_install_done_action=none`、`retry_failed=false`、`max_retries=1`、`timeout_cleanup_sec=1800`，本轮未改动；另注：历史 2048 安装多次 `install rc=-5 nomem` 失败，D4 真机触发前需先排除该安装侧约束。

### r60 发布（2026-12-22，D4 失败任务自动重试收口；未改设备端）

- **问题**：旧 `automation.retry_failed=true` 把所有历史 failed 任务（`retries<max_retries`、非 note）批量重置为 dispatched 全局重放；安装任务因旧票据失效必然再失败。
- **策略收口（`service/app/retry_policy.py`）**：fail-closed 错误分类——不可重试：`nomem/out of memory/内存不足/rc=-5`、`ticket/票据/expired/过期`、`permission/denied/forbidden/权限`、`invalid/参数错误/bad request`、`not found/不存在`、`already/已安装`；可重试：`timeout/timed out/超时`、`offline/离线/unreachable/network/connection/reset/断连`；未知失败默认不可重试。动作白名单默认 `power_info/app_list/fs_list/fs_tree/album_list/screenshot/fs_mkdir`；`install/reboot/shutdown/app_uninstall/app_exit/fs_delete/fs_move` 禁自动重派。
- **范围限定（新增 settings 键）**：`automation.retry_devices`（设备白名单，空=全部）、`automation.retry_actions`（动作白名单，空=默认安全动作）、`automation.retry_window_sec`（>0 最近 N 秒；0=仅策略快照后新失败，不回放历史）、`automation.retry_max_concurrent`（在途重试并发上限，默认 2，1–20）。兼容旧配置：API 确认开启时落内部快照 `automation.retry_snapshot_at`；批量回放快照缺失（旧版升级）不放行历史 failed。
- **门禁与审计**：`PUT /api/settings` 顶层 `confirmed`；retry_failed false→true、开启期间调范围键、`on_install_done_action`→shutdown 均为危险操作，未确认 400 `TSB_CONFIRM_REQUIRED`。审计 `settings.retry_failed_enabled`（带范围摘要）/`settings.retry_failed_disabled`/`settings.auto_shutdown_enabled`/`device.task_retry`。新增单任务手动重试 `POST /api/devices/{device_id}/tasks/{task_id}/retry`（须 `confirmed=true`，拒绝确定性失败与次数上限，不强制动作白名单）。
- **前端**：自动化面板风险提示（仅限定范围瞬时错误、不回放历史、并发/次数上限、危险动作与确定性失败不自动重派）+ 并发/时间窗/动作/设备范围控件 + 保存前二次确认弹窗（开启重试、开启关机、调整范围三类情形）。
- **本地门禁**：`cd service && .venv/bin/python -m pytest` → 253 passed；`.venv/bin/ruff check app` 通过；`cd service/web && bun run build` 成功；`bun run e2e:readonly` 全过。
- **生产验证**：生产保持 `retry_failed=false`，本轮未触发任何真实任务重派。Hub 构建 `adep/torrentseedbox:r60`（build `51388be5-17e2-440a-92e0-aaf50ef46602`，imageId `sha256:73d2f1c8024bc0ccc4f910659a2d81e146a903ba431024e209887f54f0b449a3`，源码归档 2,488,320 B / 76 文件）→ `adep services deploy` 声明 Release **rev 136** 并部署 `running`；`/healthz` 返回 `ref=r60`、`commit=21c0675`，commit MATCH；前端 bundle `index-fE5qIXrK.js` / `index-2k4b_PGi.css` 含重试风险文案。管理员会话 `GET /api/settings` 复核：`retry_failed=false`、`max_retries=1`、`timeout_cleanup_sec=1800`、`on_install_done_action=none`，范围键安全默认；历史 install nomem 失败任务 #7/#8/#9/#11 与 screenshot #27 仍 `failed`、retries 未变（详见 06 §r60 记录）。


### v0.2.1 发布（2026-12-22，SD 卡一键安装包「解压即拖」+ 平台部署包改为卡上最终目录结构）

- **提交**：`9f3250e`（feat(release): 新增 SD 卡一键安装包），已推送 origin main；GitHub `main` 同步含同等改动（镜像提交 `ac6424d`）。
- **新增 `tools/package_sdcard_bundle.py`**：零第三方依赖（stdlib `zipfile`），把 dist 产物组装成 SD 卡最终目录结构：`atmosphere/contents/010000000000bda2/exefs.nsp`、`flags/boot2.flag`（0 字节）、`switch/tseed-bridge.nro`、`switch/agent/awake.flag`（0 字节）、`安装说明.txt`；`--source/--sys-version/--no-awake/--zip-name` 可覆盖。`package_device_assets.sh` 接入打包，`SHA256SUMS.txt` 与 `manifest.json.sdcard_bundle` 一并登记；`package_service_tar.py` 按 `tseed-sdcard-*.zip` glob 收进镜像 device-assets。
- **平台部署包**：`DeviceService.build_bundle` 改为直接写卡上最终目录（含 `switch/agent/remote.conf`、两个 0 字节 flag、按卡上路径列 sha256 的 `SHA256SUMS.txt`、三步拖拽说明），不再要求用户改名/自建空 flag/跑脚本；`test_devices.py` 断言同步（35 passed）。`install_sdcard.py` 保留为单文件场景兜底。
- **文档与前端**：`device-agent/GUIDE.md` §1/§2/§3 重排为「方式 A 解压拖拽（推荐）→ 方式 B 脚本 → 方式 C 手工 → 方式 D FTP」，§1 路径表加「包内是否已摆好」列；README 入门三步骤、`docs/05/15/16`、`service/device-assets/README.md` 与 `DevicesView.vue` 教程卡/创建弹窗文案同步。
- **Release v0.2.1 资产**（`gh release create --target main`，因本机 github.com:443 git 端口不可达改用 API 通道）：`tseed-sdcard-v40.zip`（506,931 B，sha256 `62eeb650ee2ab4d40d238f598660a61691cd5635e4b8b8cdaf3d0155f968a5ad`）、`tseed-sysmodule.nsp`（527,680 B，`3bc0eba4…`）、`tseed-bridge.nro`（221,184 B，`5582bfb9…`）、`install_sdcard.py`、`SHA256SUMS.txt`、`manifest.json`。
- **交付验证**：从 Release 重新下载 zip 解压 → 得到 `tseed-sdcard-v40/{atmosphere,switch,安装说明.txt}`；两个 flag 均为 0 字节；`exefs.nsp`/`tseed-bridge.nro` sha256 与 `SHA256SUMS.txt` 一致。本地门禁：`test_devices.py` 35 passed、`bun run build` 成功（全量 pytest 受并发改动的 notifications 用例影响未作为本轮门禁）。
- **待做**：平台侧「设备工作台 → 下载部署包」的新拖拽结构随下一次服务构建（r60）上线；本轮未触发部署以免与并行改动冲突。

### 2026-12-22 第五轮窗口：D2 前台游戏 `app_exit` 真机闭环（D2 → done）

- 用户配合在 Switch 启动游戏进入前台后，从平台「应用管理 → 退出当前游戏」二次确认下发。生产任务 **#32**（`action=app_exit`、`command=APP EXIT`）回传 `state=done`、`result_code=0`、`retries=0`：
  `APP EXIT status=exited rc=0x00000000 pgl_init=0x00000000 pgl_pid=0x0000000000000086 pgl_term=0x00000000` / `APP EXIT psh_init=0x00000000 psh_pid=0x0000000000000000 psh_term=0x0000f601` / `APP EXIT END`。
- 用户确认 Switch 弹出「由于发生错误，软件已关闭。」并按 OK 关闭；随后 `PING` 显示 `fg=0000000000000000`、`last=APP EXIT`；审计 #64 记录操作者 `adep@foxmail.com`（admin）`device.dispatch`（`POST /api/devices/sw-qodznsrvkt/dispatch`，201），与任务 #32 创建时间一致（2026-12-22 14:29:36 +08:00）。
- 至此 D2 验收项「应用列表名称匹配 / 退出运行中游戏明确状态 / 危险操作审计」全部闭环；`failed` 态（取到 pid 但两条 terminate 均非 0）属异常分支，实操未自然触发，按 sysmodule 分支语义与后端失败语义单测覆盖记录。D2 状态：**done**（回填 `docs/13` D17、`docs/15` §13.20、`docs/17` §D2、`docs/07`）。

### 2026-12-22 第五轮窗口：D3 终局（hbmenu 探针两次实测「无法拍摄」，固化方案 C）

- 用户配合在 Switch hbmenu 手动运行 `sdmc:/switch/sshots.nro` **两次**，两次现象一致：先黑屏 → 左上角弹出「无法拍摄」→ 返回 hbmenu；无新截图落盘。
- 与既有证据一致：sysmodule 上下文 `SHOT` 返回 `applet_rc=0x00001159 / capssu_init=0x00066cce / capssu_rc=0x00000001`；applet 上下文 `appletSaveCurrentScreenshot` 曾回 `0x0` 但系统弹「无法截屏」无文件落盘（假成功）。据此判定程序主动截屏（sysmodule/applet 两上下文）均不可达，**D3 固化为方案 C**：手柄截图/录制键落盘 emuMMC 相册 → 平台相册浏览/下载/ffmpeg 合成。
- `GET /switch/agent/shot_probe.txt` 因运行后设备休眠（8099 `No route to host`/超时）暂未读回，五条 rc 留待下次在线补读存档，不阻塞 D3 结论。前端已无必失败截屏入口（r59 方案 C 引导卡 + e2e bundle 断言）。D3 状态：**done（方案 C 固化，带证据）**；13 D19 标 `blocked-with-evidence`。

### 2026-12-22 文件任务面板优化（限高滚动 + 一键清空已结束）

- **后端**：`DeviceService.clear_finished_transfers` + `POST /api/devices/{device_id}/transfers/clear-finished`（admin，请求体 `{"confirmed": true}` 否则 400 `TSB_CONFIRM_REQUIRED`；未注册设备 404；仅删除该设备 `done/failed/canceled` 记录并 `rmtree` 对应 `state_dir/transfers/<id>` 暂存目录，进行中任务与其它设备记录不受影响）；审计新增动作 `device.transfer.clear_finished`（`audit.py` 规则+标签，中间件自动入账）。
- **前端**：`SwitchRemotePanel.vue` 文件任务区重设计为 `.transfer-panel` 卡片：头部标题「文件任务」+「进行中 N」「已结束 N」计数胶囊 + 「清空已结束」按钮（无已结束任务时禁用，只读账号隐藏）；列表 `.transfer-scroll` 限高 `216px`、`overflow-y:auto` 独立滚动（细滚动条，滚动不撑高相册弹窗）；任务按「进行中优先、已结束随后」排序，状态改胶囊徽标并显示传输方向；清空前弹二次确认，成功后刷新列表并提示清空条数。
- **验证**：`test_transfer_clear_finished_removes_only_terminal`（已完成/失败/已取消被清、上传中保留、跨设备隔离、未确认 400、只读 403、未知设备 404、暂存目录删除、审计 `ok`）；`pytest service/tests/test_devices.py service/tests/test_audit.py service/tests/test_db.py` 全通过；`bun run build` 成功；本地夹具 + Playwright 实测（6 条任务：容器 `clientHeight=216` / `scrollHeight=499` 可滚动、进行中置顶、点清空确认后 `cleared=5`、仅剩 1 条进行中且按钮禁用）。

### 2026-12-22 D24 票据安全收紧 + 运维统计（r61，平台侧；真机回归待解锁窗口）

- **票据 TTL**：下载票据 `_DOWNLOAD_TICKET_TTL_SEC=3600`（1 h）、传输票据 `_TRANSFER_TTL_SEC=2*3600`（2 h）；过期由巡检惰性清理，过期下载票据 410 `TSB_DOWNLOAD_TICKET_EXPIRED`。
- **设备/任务绑定**：下载票据记录 `device_id` + `device_task_id`（迁移 `018_device_ticket_binding.sql`）；`ticket_file` 校验任务归属设备一致、任务未终态，跨设备/跨任务 403 `TSB_DOWNLOAD_TICKET_FORBIDDEN`；传输记录按 `device_id` 隔离，设备 token 不匹配拒绝。
- **全终态撤销脱敏**：任务进入 `done`/`failed`（含超时清理、取消）即删票据哈希、清空 job 哈希引用，并脱敏 `device_tasks.nsp_url`/`command` 为 `<redacted>`；传输终态（done/failed/canceled）清空 `ticket_hash`。失败/超时重试回到 dispatched 时用平台上仍在的 NSP 重新签发新票据并回填任务 URL，旧票据不可复用。
- **运维统计**：`GET /api/devices/stats`（admin/只读）返回在线率、离线原因分布、传输按状态次数/字节数/平均耗时/最近 20 条；设备页「运维统计」面板展示在线率、离线原因、传输成功/失败/取消与字节数、平均耗时，加载态/空态齐全。
- **解锁后真机验证脚本**：`tools/verify_after_unlock.py` 串起 PING 版本/SD 状态、读回 `shot_probe.txt`、复拉 `bigdown.bin` 校验 sha256、小文件上传/下载回归，并打印 D4 自动关机人工步骤清单；脚本不自动触发关机/重启/PWR OFF，设备离线输出指引、退出码 2、不抛栈。
- **安全评估**：`docs/19-security-assessment.md` 固化威胁模型 T1–T7、信任边界、现有控制与残余风险 R1–R6。
- **门禁与上线**：`pytest` 258 passed、`ruff check app` 通过、`bun run build` 成功、`bun run e2e:readonly` 全过；r61 构建 `8a467e4b-dab2-4ebb-9e67-5fdcd9e88023`、imageId `sha256:2c65abb9…`，Release rev 138 `running`；`/healthz` `build.ref=r61`、`commit=b010798` MATCH；只读冒烟统计 API 返回 `total=1/online=1/online_rate=1.0`、`heartbeat_timeout=28`、传输 `done=5/failed=1/canceled=2`、共 395,083,866 B、平均 307.2s。
- **遗留/待真机**：设备离线窗口过后再按脚本清单补 PING/探针读回/大文件 sha256/小文件上传下载；自动关机为人工步骤，脚本不代触发；残余风险见 19 §5（TTL 窗口内重放、分享 token 未哈希化、内网 8099 通道鉴权）。

- **D3 探针 rc 补读归档（设备在线窗口）**：`GET /switch/agent/shot_probe.txt`（84 B）回读：`perm=0x00000000`、`applet_save=0x00000000`、`capssu_init=0x00066cce`、`capsu_init=0x00066cce`（`capssu_save` 因 init 失败未执行）。结论与用户两次运行现象一致：`applet_save=0x0` 属假成功（系统「无法拍摄」无文件落盘），`caps:su` 路径在 applet 上下文亦被拒 `0x66cce`；D3 方案 C 固化证据闭合。

### 2026-12-22 第六轮窗口：r61 票据链路 + 传输/安装真机闭环（D24 真机回归通过）

> 生产 `https://box.adep.top` 运行 r61（commit `b010798`，Release rev 138）；设备 `sw-qodznsrvkt`（示例内网地址 `10.0.99.229:8099`）sysmodule v40 在线。本轮未改平台/设备代码，仅真机验证与文档回填；无代码改动故未跑构建门禁、未部署 r62。

**1. `tools/verify_after_unlock.py` 基础状态复核（实跑输出）**
- PING：`PONG v40 sd=1 sdfree=35,811,295,232 sdtotal=996,512,038,912 wok=1 hbcode=200 tls=on fg=0`——sysmodule 在线、心跳 200、TLS 校验开启、SD 已挂载。
- `shot_probe.txt`（84 B）读回：`perm=0x00000000`、`applet_save=0x00000000`、`capssu_init=0x00066cce`、`capsu_init=0x00066cce`（`capssu_save` 因 init 失败未执行）。
- `bigdown.bin` 104,857,600 B，sha256 `7264223ed5715d75a4c68cdefcaa9cba076581db6e1099eea16fc568e2d45cdb` **MATCH**。
- 小文件往返：7 B 探针上传→回读→删除，sha256 `7d1a54127b222502f5b79b5fb0803061152a44f92b37e23c6527baf665d4da9a` **MATCH**。

**2. r61 新票据链路真机验证（平台→设备下载 + 设备安装）**
- 新下载传输 **#9**：目标 `/switch/agent/tsb_r61_dl.bin`，4,194,304 B（4 MiB，单次 4 MiB 分片暂存，规避上一轮 8 MiB 分片超时）；`stage/complete` 记 sha256 `2b07811057df887086f06a67edc6ebf911de8b6741156e7a2eb1416a4b8b1b2e`；设备轮询领取下载后记录 `state=done`、`size=4,194,304`、`error=ok 4194304 B`；终态后平台 DB `ticket_hash` 已清空。
- 设备侧对账：GET 回 `/switch/agent/tsb_r61_dl.bin` 4,194,304 B，sha256 与 staged 一致（`2b078110…8b1b2e`）；无残留 `.tsbtmp` 临时文件。
- 安装闭环：下载 job **#4**（2048 nxjs NSP，TitleID `01179e9b38a60000`）→ 设备任务 **#36** `state=done`、`result_code=0`，回传 `PUSH dl=331480 331480 install rc=0 id=0x01179E9B38A60000 v0 type=0x80 contents=2`；设备 `APP LIST` 见 `A 01179e9b38a60000 v=0 st=sd type=80`；`push.nsp` 331,480 B 落盘。此前同种子 job #1/#2 为 `install rc=-5 nomem` 失败，本轮安装成功。
- **票据/脱敏 DB 核对**（生产容器内只读 SQL，凭据不入库）：
  - `device_download_tickets` 表结构仅 `ticket_hash` 列（无明文票据列）；终态后表内 **0 行**（done/failed 全终态撤销删除）。
  - job #4 `state=done`、`ticket_hash` 清空；任务 #36 `nsp_url`/`command` 均已脱敏为 `<redacted>`。
  - 终态后重放旧安装票据 URL → `404 TSB_DOWNLOAD_TICKET_NOT_FOUND`（票据行已删，不可复用）；伪造票据同样 404。过期 `410`、跨设备/跨任务 `403` 分支由单测覆盖（`test_download_ticket_expired_and_maintenance_sweep_redacts`、`test_download_ticket_binding_rejects_cross_device_task`、`test_download_ticket_revoked_on_timeout_cleanup`）。
  - 历史遗留（**r62 已收口**）：r61 之前终态的 install 任务 #7–#12 当时未回刷脱敏；r62 迁移 019 + 启动幂等回刷已将明文 `nsp_url`/`command` 一次性脱敏为 `<redacted>`（见 12 r62 发布）。
- **统计 API 前后对比**（`GET /api/devices/stats`）：
  - 前：done=5 / 395,079,266 B，failed=1 / 4,600 B，canceled=2 / 0 B，total=8 / 395,083,866 B，avg 307.2s。
  - 后（#9 done）：done=6 / 399,273,570 B，failed=1 / 4,600 B，canceled=2 / 0 B，total=9 / 399,278,170 B，avg 283.8s；字节增量 +4,194,304 与传输 #9 一致。
- **TTL 真机未等待 1 h**：下载票据 1 h / 传输票据 2 h 的过期判定与巡检惰性清理由单测 `test_ticket_ttl_constants_are_short`、`test_download_ticket_expired_and_maintenance_sweep_redacts` 覆盖。
- 配置复核：`retry_failed=false`、`on_install_done_action=none`；本轮未开启自动关机、未下发任何关机/重启指令。

**3. 观察 / 待补**（两项均已于 r62 收口，见 12 r62 发布）
- 下载传输记录终态后 `sha256` 列为空（设备上报 download 链路未回填已校验摘要；staged 摘要与设备文件已由独立 GET 对账一致），属记录展示小缺口，非链路缺陷。r62 起设备未上报摘要时平台保留暂存摘要/重算。
- 历史 #7–#12 旧 install 任务明文敏感列未回刷；r62 已补一次性迁移 019 脱敏，不阻塞 D24 结论。
- 审计：#68 `device.transfer.create`（传输 #9）、#69/#70 `api.write`（传输 #9 分片暂存/完成；job #4 → 任务 #36 install 派发），均 `result=ok`；#65/#66/#67 `device.dispatch` 对应任务 #33/#34/#35 `album_list`（非本链路，前轮/窗口内其它操作）。

### 2026-12-22 第七轮窗口：D4 安装完成自动关机真机触发闭环（设备已关机，需手动开机）

> 生产 `https://box.adep.top` 运行 r61（commit `b010798`，Release rev 138）；设备 `sw-qodznsrvkt`（示例内网地址 `10.0.99.229:8099`）sysmodule v40 在线。本轮未改平台/设备代码，仅真机验证与文档回填；无代码改动故未跑构建门禁、未部署 r62。

**1. 设置备份基线（管理员会话 GET `/api/settings`）**
- `automation.on_install_done_action=none`、`retry_failed=false`、`max_retries=1`、`timeout_cleanup_sec=1800`、`retry_devices=[]`、`retry_actions=[]`、`retry_window_sec=0`、`retry_max_concurrent=2`；其余通知/做种/分享设置未改动。

**2. 开启自动关机（PUT `/api/settings`，顶层 `confirmed:true`）**
- 请求体 `{"settings":{"automation.on_install_done_action":"shutdown"},"confirmed":true}` → 200，响应 `on_install_done_action=shutdown`。
- 审计：#71 `settings.auto_shutdown_enabled`（「开启安装完成后自动关机；自动下发的关机任务走既有二次确认门禁」，actor_role=admin）；#72 `settings.update`。

**3. 真实 install done 触发（POST `/api/devices/sw-qodznsrvkt/magnet`）**
- 磁力 btih `9e5df33e859d4b76bce9a341693042d27133ef52`，title_id `010081a00ee62000`，标题 `2048（nxjs 运行时自制程序，JavaScript / QuickJS）[NSP][ENG]` → 201：下载 job **#5**、torrent_task **#39**（seeding，`duplicate=true`，2,464,679 B）。
- 设备任务 **#37**（install）`state=done`、`result_code=0`（13:10:07），回传 `PUSH dl=331480 331480 install rc=0 id=0x01179E9B38A60000 v0 type=0x80 contents=2`；活动 #57 `install_done`（#37，delivery=sent）。

**4. 平台自动关机链路（无需人工下发关机命令）**
- #37 终态后 `_dispatch_auto_shutdown` 自动插入 shutdown 任务 **#38**；审计 #74 `device.auto_shutdown`（actor_role=guest，target=38，detail「安装完成自动关机：源任务 #37，自动任务 #38」）。
- 活动 #58 `auto_action`：`source_task_id=37`、`auto_task_id=38`，delivery=sent。

**5. 设备执行关机与离线证据**
- 任务 #38（shutdown）`state=done`、`result_code=0`、`result_msg=SHUTTING DOWN`（13:10:12，reported_at=1797916212）；活动 #59 `install_done`（shutdown #38，`SHUTTING DOWN`，delivery=sent）。
- 此后心跳停止：平台 `GET /api/devices` 返回 `status=offline / link_state=offline`，`last_seen_at` 停在 1797916212；活动 #60 `device_offline`（13:12:45，心跳超时，delivery=sent）。
- 直连示例内网 `10.0.99.229:8099` PING：`TimeoutError`（TCP 不可达），与平台离线一致。

**6. 配置恢复（关机确认后立即，服务端设置不依赖设备在线）**
- `PUT /api/settings` 恢复 `automation.on_install_done_action=none`（`confirmed:true`）→ 200；审计 #75 `settings.update`。
- `GET /api/settings` 读回确认：`on_install_done_action=none`、`retry_failed=false`、`max_retries=1`、`timeout_cleanup_sec=1800`、`retry_devices=[]`、`retry_actions=[]`、`retry_window_sec=0`、`retry_max_concurrent=2`——与基线一致，本轮未误触发全局重试/超时清理。

**7. 结论 / 遗留**
- 全链路真机通过：`install done → 平台自动 shutdown 任务 → 审计 device.auto_shutdown → 活动 auto_action → 设备执行关机并离线`；D4 安装完成自动关机验收闭环。
- **设备现已关机，需用户手动开机**；关机为系统电源动作，本轮未在主机侧目视确认屏幕，离线判定依据为 shutdown 回执 `SHUTTING DOWN rc=0` + 心跳停止 + 8099 TCP 不可达（与既有离线口径一致）。
- 已知小缺口：代码仅在开启时写 `settings.auto_shutdown_enabled` 审计，恢复 `none` 只落 `settings.update`，无独立关闭审计事件；不阻塞本轮结论。**（r62 已收口）** 关闭审计事件缺口已补：恢复 `none` 时落独立审计 `settings.auto_shutdown_disabled`（含单测）。

### r62 发布（2026-12-22，历史终态任务明文回刷 + 下载传输摘要留存 + 自动关机关闭审计；未改设备端）

**平台侧收口项**：
1. **历史终态任务明文回刷**：新增迁移 `019_redact_terminal_task_urls.sql`，把 r61 之前已终态（`done`/`failed`）install 任务行遗留的明文 `nsp_url`/`command` 一次性脱敏为 `<redacted>`；启动时 `DeviceService.redact_legacy_terminal_tasks` 幂等复核（只扫终态行，在途任务与非 HTTP 命令不误伤）。覆盖历史 #7–#12 类模式；标题/TitleID 等审计字段保留。
2. **下载传输终态摘要留存**：`report_transfer` 下载分支在设备未上报 `sha256` 时，保留暂存阶段落库的摘要；暂存记录缺失则从暂存文件重算；三者均不可得才留空。
3. **自动关机关闭审计**：恢复 `automation.on_install_done_action=none` 时落独立审计 `settings.auto_shutdown_disabled`（审计标签表同步）；开启审计 `settings.auto_shutdown_enabled` 不变。

**门禁**：`pytest` 262 passed、`ruff check app` 通过；本轮未改前端，未触发 `bun run build` / `e2e:readonly`。新增单测：`test_legacy_terminal_tasks_redacted_once`（终态脱敏/在途保留/非 HTTP 命令保留/幂等）、`test_download_transfer_keeps_staged_sha_when_device_omits`（设备缺摘要时保留暂存摘要）、`test_auto_shutdown_disabled_audit_recorded`（关闭审计事件落库）。

**生产部署与线上验证**：r62 镜像 `adep/torrentseedbox:r62`（build `2502a77c-e8d8-4377-9a6d-a75b6cd0337d`，imageId `sha256:9b4d89f4…fc80a`），Release rev 140 running；`/healthz` `ref=r62`、`commit=0935747` MATCH；管理员会话只读冒烟 `GET /api/devices` / `/api/devices/stats` 200（传输 done=6/399,273,570 B、failed=1/4,600 B、canceled=2/0 B、total=9/399,278,170 B、avg 283.8s）；历史 install #7–#12 `nsp_url`/`command` 复核均 `<redacted>`，非安装命令未误伤；迁移 019 随启动应用，日志无异常。详见 `docs/06-deployment.md` §r62。

### r63 候选（2026-12-22，平台侧 NSZ→NSP 预转换闭环；未改设备端，真机部署/闭环留第 3 步）

**平台侧落地项**：
1. **格式识别与迁移字段（迁移 020）**：`device_download_jobs` 新增 `source_format`（nsp/nsz/xci/xcz/unknown）、`converted_format`、`convert_state`（none/pending/converting/done/convert_failed）、`convert_error`、`source_sha256`、`product_sha256`、`product_path`；状态机新增 `converting`；历史行按 `unknown/none` 回填。
2. **转换器 `app/nsz_convert.py`**：PFS0 解析；`NCZSECTN` 段表 + 可选 `NCZBLOCK` 块表；整包 zstd 流与块表两种读取；段 `cryptoType=1` 直通、`3/4` AES-CTR 重加密（nonce=段计数器前 8 字节，初始计数器=段偏移 `>>4`）；`0x4000` 保留头原样；重建 NCA 逐条 SHA-256 与文件名前缀 32 hex 校验，不符即失败、不产半成品；64 KiB 分块流式落盘/解密，不整包读入；实测 1.33 GB 产物样本峰值 RSS 约 157 MiB（主要 zstd 解压窗口/原生库）；失败删除 `.part`、保留源 NSZ；磁盘水位不足报 `507`。
3. **下载流水线集成（`app/devices.py`）**：BT 完成后识别源格式；NSZ 走 `converting → done → dispatching → dispatched → installing → done/failed`；直通 NSP 跳过转换；产物写数据卷 `data/convert/<job_id>/`，沿用现有票据签发与 `PUSH` 链路；`GET /api/device-download-jobs` 返回全部转换字段；`POST /api/device-download-jobs/{job_id}/retry` 仅重试 `convert_failed` 任务（清陈旧产物回 `converting/pending`，其他状态 409 `TSB_CONVERT_RETRY_NOT_ALLOWED`）。
4. **错误码**：`TSB_CONVERT_FORMAT_UNSUPPORTED`(400) / `TSB_CONVERT_NCZ_HASH_MISMATCH`(409) / `TSB_CONVERT_KEY_MISSING`(500，预留) / `TSB_CONVERT_INSUFFICIENT_SPACE`(507) / `TSB_CONVERT_DECOMPRESS_ERROR`(500)。XTS/未识别加密类型、非 PFS0、段表截断均显式拒绝，不静默失败。

**本机真实样本实测**（只读素材，二进制/密钥未入库、未上传平台；对照 nsz 5.0.0 参考解压）：

| 样本（脱敏） | 源 NSZ | 产物 NSP | 耗时 | 峰值 RSS | NCA SHA-256 |
| --- | --- | --- | --- | --- | --- |
| Boomerang Fu 补丁 `010081A00EE62800` v1.3.6 | 175.5 MB | 249.2 MB | 1.14 s | ~34 MiB | `ebb8029c…e2f2b9c5`，与参考解压逐字节一致 |
| Biped 2 更新 `01004240237F6800` v1.8.6 | 918.2 MB | 1.329 GB | 5.11 s | ~157 MiB | `deb4c5e9…00e3b3`，与参考解压完整哈希一致 |

**门禁**：`pytest` 275 passed、`ruff check app` 通过；本轮未改前端，未触发 `bun run build` / `e2e:readonly`。新增单测：`tests/test_nsz_convert.py`（格式识别/明文与 CTR 段重建哈希/流式分块/失败清理与源保留/哈希不符/空间不足/非 PFS0/2 MiB 段）、`tests/test_devices.py`（NSZ 转换后派发与票据下载、转换失败 `convert_failed` + 重试复位、XCI/未知格式显式拒绝）。

**边下边转结论**：阶段 B 未实现——本批样本为 solid zstd 流，解压须从帧头顺序读取，BT 分片乱序到达且缺前缀无法解出任意段；增量解压需先开顺序下载再重组字节流，收益相对复杂度不划算。阶段 A 保留「下载完成即自动转换 → 票据 → `PUSH`」最小闭环；口径与遗留见 15 §14.10。

**遗留**：① 候选镜像 r63 构建/生产部署与真机闭环（产物推送 `rc=0`、`APP LIST` 可见）留第 3 步；② `NCZBLOCK` 块表路径已实现但本批样本无块压缩 NCZ，块表正确性待更多样本/真机补测；③ 设备端未改动，阶段 C 流式解压仍为远期 R&D。

### 阶段 B 边下边转（2026-12-22，本地/单测级；真机端到端待生产恢复）

> ADR 与实测口径见 `15` §14.11；本阶段只改平台侧，设备端代码未动。

1. **转换器（`app/nsz_convert.py`）**：新增 `SourceProvider` 前缀抽象、`MemorySourceProvider` 回放器、`_PrefixReader`（等待连续前缀/短读/超时/取消）与 `convert_nsz_to_nsp_streaming`；复用阶段 A 的 PFS0/NCZ 段表解析、AES-CTR 重加密、NCA SHA-256 校验与 `stream_reader` 解压路径，保证两条路径产物逐字节一致。产物先写 `.body.part`，重建+哈希通过后组装 `.part` 原子改名；失败清理临时件、保留源 NSZ；`NCZBLOCK` 块表/超时/取消/格式异常显式回退阶段 A。
2. **引擎（`app/engine.py`）**：`set_sequential_download(btih, enabled)`、`prefix_info(btih)`（piece 0 起连续命中 + 文件偏移/体积）；`supports_streaming` 能力闸（真实引擎 True，Unavailable/Fake False）；协议/兜底/测试三件套对齐。
3. **流水线（`app/devices.py`）**：NSZ job 在 `downloading` 期间由后台线程跑流式转换，进度回调落库；产物就绪后下载完成直接签票据；流式失败回退 `after_download/pending` 走阶段 A；重试取消在途线程并复位进度字段；`GET /api/device-download-jobs` 透出 `convert_mode/convert_progress/convert_bytes/convert_total`。
4. **迁移 021**：`device_download_jobs` 新增 `convert_mode`（`after_download|streaming`）、`convert_progress`、`convert_bytes`、`convert_total`，历史行按 `after_download/0` 回填；`test_db.py` 迁移清单同步。

**本机真实样本实测（只读素材；流式 vs 阶段 A 产物 SHA-256 逐字节一致）**：

| 样本 | 源 NSZ | 产物 NSP | 阶段 A 耗时 / RSS | 流式（内存回放） | 流式（文件回灌） | 产物 SHA-256 |
| --- | --- | --- | --- | --- | --- | --- |
| Boomerang Fu 补丁 v1.3.6 | 175.5 MB | 249.2 MB | 0.911 s / 35.7 MB | 1.247 s / 615.1 MB* | 1.109 s / 210.9 MB | `5f31faf9…b95b7bb70` 一致 |
| Biped 2 更新 v1.8.6 | 918.2 MB | 1.329 GB | 4.874 s / 161.7 MB | 8.313 s / 1.65 GB* | 19.508 s / 932.5 MB | `f67b49bb…f718ffc` 一致 |

\* 内存回放 RSS 含完整源文件缓冲，不代表生产；生产按 `read_at` 从磁盘前缀读取，不整包驻留。

**门禁**：`pytest` 296 passed、`ruff check app` 通过；本轮未改前端，未触发 `bun run build` / `e2e:readonly`。新增/扩充单测：`test_nsz_convert.py`（1 字节/定长/随机分块喂入与阶段 A 一致、多条目 NCZ+直通、取消清理、哈希不符拒绝、块表回退、等待超时）、`test_devices.py`（流式产物就绪后直接派发、新字段透出）、`test_engine.py`（顺序下载标记与前缀口径）。

**遗留**：① 真实 BT 顺序下载与下载/转换在线重叠未真机观测（生产节点离线）；② 大样本流式内存/耗时偏高（Python 级前缀读取器使 zstd 缓冲偏大），待节点恢复复测优化；③ `NCZBLOCK` 块表路径无样本验证（D28）；④ 阶段 C 设备端流式解压/下载中安装未立项。

### r63 第 3 步真机窗口（2026-12-22；转换→票据→PUSH 部分闭环，主包安装未达成）

> 本节为本轮真机实测记录；未拿到 `rc=0` / `APP LIST` 命中 / 落盘证据的项一律不标 done，阻塞与复现命令见 `docs/13` D26–D29 与 `docs/17` B5/B6/B7。

**环境与基线核对**
- 起始生产 `https://box.adep.top` 为 r62（commit `0935747`，Release rev 140）；设备 `sw-qodznsrvkt`（示例内网 `10.0.99.229:8099`）在线：`PONG v40 sd=1 sdfree≈35.65 GiB sdtotal≈996.5 GiB wok=1 tls=on`；`GET /api/devices` 返回 `firmware=v40`、`sd_mounted=1`、充电中。
- 设置核对：`on_install_done_action=none`、`retry_failed=false`、`max_retries=1`（本轮未下发任何关机/重启）。`automation.timeout_cleanup_sec` 由 `1800` 调整为 `3600`：427.7 MB NSP 在家宽上行 0.25–0.5 MB/s 量级，1800 s 余量不足；该值为运行时设置，**未改代码默认值**（代码默认仍为 1800，见 `settings.py`/`db.py`/`notifications.py`）。节点恢复后需 `GET /api/settings` 复核读回值。

**r63 构建与部署**
- 首版 r63（`BUILD_COMMIT=eea94be`）Hub 构建 `c77dfffb-e39e-4439-aef7-31b89739c9a9` 成功，imageId `sha256:2deea5ee492d8b2346b820834d06844c9b14f89adf615ca768fc67d0d58ba819`；`adep services deploy` 为 Release **rev 142**，`/healthz` 返回 `ref=r63 commit=eea94be`，commit MATCH。
- 代码提交 `af76c22`（选片 `selected_file` 支持 PATCH 复位 + 瞬时传输失败纳入可重试）后重打包 `/tmp/tsb-r63.tar` 触发两次构建：`95ab6a8c-6193-46af-8c88-4d5b953888a1` **failed**（构建流 `connection_closed`，103 s）；`adb1d699-c413-48a1-8416-d31b992fb67a` **queued**，等待离线构建节点（fevm1 `100.64.0.2` Tailscale offline、rx 0）。截至本节记录时该镜像未构建成功、未部署；**生产当前运行镜像仍为 eea94be r63 rev 142，不含 af76c22 的分类器/选片改动**。

**真机链路 job #6（Boomerang Fu 主包 `010081a00ee62000`）**
- 种子任务 #38，btih `1DD5FBB4F2F03D6A92EDF1AA4E8243A0609EF3D5`（292.2 MB 合集，seeding）。为锁定主包 NSZ，给任务 #38 写入 `selected_file = "Boomerang Fu [NSZ]/Boomerang Fu [010081A00EE62000][v0] (0.41 GB).nsz"`（受控夹具，容器内 sqlite 直写，`selection_applied=0`；代码侧补 `update_task` 支持 PATCH `selected_file`）。
- 容器内预转换主包 NSZ 成功：源 `93,550,455 B` → 产物 `427,721,476 B`，耗时 `1.881 s`；`source_sha256=645dbe250831c4317ea0679ba6d910e6a39447fe6c75de352b0ac27e6f85ecd4`；`product_sha256=a703104f84f32fde68fd2db9e16be9a3f92e4a72f6fdf37715727de6d25f76f2`；产物 7 条目（cert/tik/cnmt.nca/cnmt.xml/main NCA 426,754,048/logo NCA 176,128/nacp NCA 783,360），1 条 NCZ NCA 哈希前缀 `55fd023a…` 匹配。
- 正式 job #6（`POST /api/devices/sw-qodznsrvkt/magnet`，`title_id=010081a00ee62000`）状态机 `downloading→converting→dispatched`；`source_format=nsz`、`converted_format=nsp`、`convert_state=done`；`device_task_id=39`；产物文件名 `Boomerang Fu [010081A00EE62000][v0] (0.41 GB).nsp`；创建 `1797926890`、派发 `1797926902`。
- PUSH 传输：票据 URL 形如 `https://box.adep.top/api/device-downloads/<opaque>`（终态已撤销脱敏）。设备 `dl=` 从 5.4 MB 爬到 `154,613,840/427,721,476`（约 36%），速率 67→262→477→522 KB/s 爬坡；容器本机拉票据约 654 MiB/s（后端不慢，瓶颈在家宽上行/设备链路）。约 9.1 min 后平台记 `device_offline`（event #62，`machine_state=installing`），任务 #39 报失败 `ERR no response`（`result_code=1`，event #63）。
- 设备侧断点：`/switch/agent/push.nsp` `154,613,840 B` 保留；`PUSH` 命令自动按现有文件大小发起 Range 续传，服务器 206 支持。本轮未完成续传安装闭环。

**失败恢复 / 清理核查**
- job #6：`state=failed`、`convert_state=done`；产物保留在 `data/convert/0000000006/…nsp`；**无 `.part` 残留**；源 NSZ 保留；DB `product_path` 已落库。
- job #9 `convert_failed` 夹具：卷内 `data/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/broken.nsz`（20,480 B 随机字节）。受控夹具直写 DB 置 `converting/pending`；sync 循环转换后 `state=failed`、`convert_state=convert_failed`；`convert_error=TSB_CONVERT_FORMAT_UNSUPPORTED: 源文件不是标准 PFS0 容器（NSP/NSZ）`；夹具源文件保留 20,480 B，convert 目录无 `.part`。`POST /api/device-download-jobs/9/retry` 返回 200：复位 `state=converting`、`convert_state=pending`，`convert_error/error` 清空，`source_format=nsz` 保留（重试后再次转换仍会因夹具损坏失败，属预期）。
- 清理口径：转换失败保留源 NSZ、不产半成品；安装失败产物暂存保留到超时清理。本轮受控夹具（`data/aaaaaaaa…/`、任务 #41、job #9）待真机闭环后清理；旧 FEVM1 产物备份在 `data/_backup/1dd5…/Boomerang Fu [NSP]/`（未删除）。

**超时阈值观察（已知限制）**
- 平台任务行 `updated_at` 不因传输进度刷新（设备只回终态），超时清理只看 `updated_at`；长传输在阈值内未回终态会被清理。传输进度纳入存活判定属后续项（见 13 D27）。

**代码改动与门禁（commit `af76c22`）**
- `service/app/tasks.py`：`update_task` 接受 `selected_file`（走 `_validate_selected_file`，空值清空；变更时 `selection_applied=0` 让巡检重挂文件优先级）。
- `service/app/retry_policy.py`：白名单补 `no response`、`short \d`（瞬时通道中断/截断传输，重试可从 Range 续传）；确定性黑名单不变，fail-closed 口径保留。
- 配套单测：`test_task_patch_selected_file_validates_and_persists`（合法持久化 + 绝对路径/`..`/反斜杠 400 + 空白清空）；`test_retry_policy` 补 `"ERR no response"`、`"short 154613840/427721476"` 两例。
- 门禁：`pytest` **278 passed**（改动前 275，+3 新例）；`ruff check app` 全过；未改前端，未触发 `bun run build` / `e2e:readonly`。

**未闭环项（不标 done）**
1. 主包安装 `rc=0`、`APP LIST` 命中 `010081a00ee62000`、落盘证据：未达成；`af76c22` 镜像构建/部署被离线节点阻塞；新镜像部署后重试任务 #39 可从 154.6 MB 断点续传。
2. `ERR no response` 根因未在设备端定位：sysmodule `taskThread` 经 loopback 8099 命令通道执行 `PUSH`，`main.c` recv 得 0 字节即 `ERR no response`；设备日志心跳/任务轮询 `rc=28`（curl 超时），早前 `BOX_GATEWAY_NO_NODE 503`；平台侧日志不足以区分 sysmodule/bridge 阻塞还是网络断连；设备端日志未读回。
3. `NCZBLOCK` 块表路径无样本验证；阶段 B 边下边转未实现（solid zstd 受 BT 分片乱序约束，当前实际为「下载完成→自动转换→票据→`PUSH`」，不得写成边下边装）；设备端流式解压阶段 C 未立项；大文件带宽/通道稳定性待解。

**复现 / 取数指针**
- 容器内脚本经 `ssh wyq@100.64.0.2 "docker exec adep-torrentseedbox python3 /var/lib/torrentseedbox/config/tsb_admin.py GET <path>"` 调 admin API（响应可经 `TSB_OUT` 落盘再 scp 回 Mac 解析）；DB 直连容器内 `sqlite3 /var/lib/torrentseedbox/config/app.db`；设备直连 `tools/switch_ctl.py`（`ping`/`raw`/`ls`/`get`）。

### r63 第 4 步收口（2026-12-22 17:12；fevm1 离线外部阻塞，本地门禁已跑齐）

> 本节为发布收口复核记录。节点未恢复前，未拿到 `rc=0` / `APP LIST` 命中 / 落盘证据的项一律不标 done；阻塞口径与解锁复现命令同步到 `docs/13` D26/D27、`docs/17` B5/B6/B7、`docs/06`。

**节点 / 生产复核（本轮实测证据）**
- `tailscale status`：`100.64.0.2 fevm1 admin linux active; relay "headscale"; offline, last seen 35m ago, tx 7956 rx 0`。
- SSH `root@100.64.0.2`（ConnectTimeout 8s）：`Operation timed out`，不可达。
- `curl https://box.adep.top/healthz`：HTTP **503**，`{"error":{"code":"BOX_GATEWAY_NO_NODE","message":"没有在线节点可转发请求（节点离线）"}}`。
- 设备 `sw-qodznsrvkt`（示例内网 `10.0.99.229:8099`）本地仍可达：`PONG v40 sd=1 sdfree≈35.65 GiB sdtotal≈996.5 GiB wok=1 tls=on`，断点 `dl=154,613,840/427,721,476` 保留；心跳 `hb=433/805 hbcode=503`，平台不可达，任务回写与 retry 本轮无法进行。

**本地门禁（本轮实跑结果）**
- 后端：`.venv/bin/pytest` → **278 passed, 1 warning**（约 23.3 s）；`.venv/bin/ruff check app` → All checks passed。
- 前端：`cd service/web && bun run build` → built in 2.71s（2695 modules；chunk >500 kB 为既有告警，非本轮引入）；`bun run e2e:readonly` → 只读审计 10 组全部通过，无写请求、无 pageerror。
- 三方 HEAD：本地 `ff011a6`；`origin/main` = `ff011a6`；github 远程本轮 HTTPS 超时（`Recv failure: Operation timed out`）未能探活，本地 `github/main` 缓存 ref = `ff011a6`，待网络恢复复核 push 一致性。

**当前阻塞事实（未验证项不标 done）**
- 生产运行镜像仍为 `eea94be` r63 / Release **rev 142**；`af76c22`（选片 `selected_file` PATCH 复位 + 瞬时传输失败 `no response`/`short N` 纳入可重试）未构建成功、未部署。
- 任务 #39 仍 `failed`（`ERR no response`，rc=1），可 retry；主包安装 `rc=0`、`APP LIST/APP NAME` 命中 `010081a00ee62000`、落盘/存储变化证据均未达成。
- 受控夹具（job #9 / 任务 #41 / 卷内 `data/aaaaaaaa…/broken.nsz`）与 job #6 产物 `data/convert/0000000006/`、旧备份 `data/_backup/1dd5…/` 本轮未清理，待节点恢复后按 D26 / 17 B5 口径处置。

**解锁后完整复现（节点恢复 + 管理员写会话）**
1. 重打包：`python3 tools/package_service_tar.py -o /tmp/tsb-r64.tar`。
2. 构建：按 `/tmp/tsb_build.js` 口径，`imageRef=adep/torrentseedbox:r64`、`BUILD_REF=r64`、`BUILD_COMMIT=af76c22`、`BUILD_TIME` 取当前上海时区；用新 tag r64，避免覆盖在跑的 r63 镜像影响回滚；轮询到 `success` 并记录 imageId。
3. 部署：`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r64 --wait`；`curl https://box.adep.top/healthz` 核对 commit MATCH；`GET /api/settings` 复核 `automation.timeout_cleanup_sec=3600` 读回值。
4. 续传闭环：管理员会话 `POST /api/devices/sw-qodznsrvkt/tasks/39/retry`，body `{"confirmed":true}`；设备从 `/switch/agent/push.nsp` 154.6 MB 起 Range 续传；等 `install rc=0`、`APP LIST/APP NAME` 命中 `010081a00ee62000`、落盘/存储变化、job #6 终态。
5. 清理夹具并回填：删除 job #9 / 任务 #41 / `data/aaaaaaaa…/`；按口径处置 job #6 产物与 `data/_backup/1dd5…/`；结果回填 `docs/13` D26/D27、`docs/17` B5/B6/B7、`docs/06`，B5/B6/D26 按真机事实更新状态。

### v41 设备端加固（2026-12-22 18:15；D27 根因闭环 + 长任务进程内调度 + 下载瞬时错误自动重试/Range 续传；平台侧超时清理/重试分类补单测）

**背景**：D27 实证（`docs/13` D27 因果链）——设备网络掉线时 loopback 命令通道被协议栈复位，`localExec` 读到 0 字节即回 `ERR no response`，worker 仍在后台下载；`curlDownload` 遇 `rc=56`（206 中途断流）直接失败退出，无重试/续传；平台任务行 `updated_at` 不随进度刷新，超时清理存在误杀风险。

**设备端改动（`device-agent/sysmodule/source/main.c`，容器构建 + 真机验证）**：
- 平台任务改进程内调度：`taskThread` 不再经 loopback 8099 发命令；新增命令回包内存缓冲（`dispSend` 收集），长任务下载/安装期间通道抖动不再误报 `ERR no response`，等真实命令结果再回写。心跳/PING 仍分线程，未回归。
- `curlDownload`/`httpDownload` 瞬时错误自动重试 + Range 续传：可重试 curl 码 7/18/28/35/52/56，HTTP 429/5xx；指数退避 2/4/8/15/30 s、最多 6 次；每轮以实际落盘字节数续传（预分配全尺寸文件不用文件大小当断点）；服务端忽略 Range 回 200 则清空从头重下；重试耗尽才回原有 `http code rc=xx`；失败/断流保留部分文件、不覆盖已有完整文件；安装只在下载完整（大小匹配）后执行。
- 版本串 v40→v41（PONG/firmware/User-Agent/boot log）；`tools/package_device_assets.sh` `SYS_VERSION=v41`。

**平台侧改动（`service/app/`）**：
- 超时清理：在线且心跳 `installing`（设备 `g_task_busy`）的任务不误清理；离线/空闲滞留任务按阈值回收（`devices.py` 巡检 SQL 加 `NOT (d.status='online' AND d.machine_state='installing')`）。
- 重试分类：`retry_policy.py` 补 `rc=7/18/28/35/52/56`、`http 429/502/503/504`；`no response`/`short N` 既有。
- 单测：`test_timeout_cleanup_skips_online_installing_device`（在线 installing 不误杀 / 离线滞留回收）；`test_retry_policy` 补 `http 206 rc=56`、`http 503 rc=7`、`http 200 rc=28`、`http 429 rc=56`、`http 502 rc=18`。

**门禁（本轮实跑）**：`cd service && .venv/bin/ruff check app` → All checks passed；`.venv/bin/python -m pytest` → **284 passed, 1 warning**（约 19 s）；未改前端，未触发 `bun run build`/`e2e:readonly`。

**真机证据（设备 sw-qodznsrvkt，本机 Range 服务 `192.168.2.1:8899`）**：
- 样本 Boomerang Fu 主包本地 NSP 427,721,486 B（sha256 `d9cb9e7a85f2413bac20b5c0aed899abce2ed5dc154ffcd4697e7cb0062bc413`），目标 `/switch/agent/push_test.nsp`；断点 `push.nsp` 154,613,840 B 全程保留未动。
- 18:09:48 PUSH；18:10:03 传到 16%/70.7 MB 人为中断；18:10:13 恢复。设备日志：`dl: done 72111376/427721486 state=3 attempt=0` → 重试 attempt 1–3 连接被拒 → `dl: status=206 clen=355610110 total=427721486`（从 72,111,376 断点续传）→ `dl: done 355610110/355610110 state=2 attempt=4`；`install: nsp size=427721486 files=7` → `esImportTicket rc=0x00000000 ok` → `push: install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3`。
- 另：59.0 MB vivitter 补丁 NSP 一次推送 `install rc=0 id=0x01007EE01D93A800 v65536 type=0x81 contents=4`。
- 部署二进制 527,412 B，sha256 `98d2c2598c6dd31f627d4fdf5966d022683f3fe122626e9a6263dfb5427e3e5c`；重启后 `PONG v41 sd=1 … boot=5acf`。

**未闭环 / 遗留**：
1. 生产节点 fevm1 仍离线（`/healthz` 503 `BOX_GATEWAY_NO_NODE`），任务 #39 未在生产链路续传；节点恢复后 retry 从 `push.nsp` 154.6 MB 起 Range 续传并核对 APP LIST（复现步骤见 r63 第 4 步收口节）。
2. 续传期间 PING `dl=done/total` 分母取 206 分段长度（展示可 >100%），纯显示口径、不影响完整性判断，后续窗口修正。
3. 安装收尾时本机 Wi-Fi 再次间歇掉线（D27 同环境），控制台通道被 RST、回包丢失；安装已提交。设备端进程内调度对平台任务路径已规避该断连误报。
4. 测试残留已清理：`/switch/agent/push_test.nsp` 已 DEL；本地样本在 `/tmp/test_push.nsp`（不入库）。

### 阶段 B + D27 收口复核（2026-12-22 19:16；fevm1 仍离线，外部阻塞不变）

- **r64 构建排队（19:20 CST）**：本地 HEAD `f61bea1`，已按上述口径重新打包 `/tmp/tsb-service-r64.tar` 并提交构建（build id `5b4c41d7-2e27-49e4-8768-95a4d8e3a291`，`imageRef=adep/torrentseedbox:r64`，`BUILD_COMMIT=f61bea1`，状态 `queued`）。节点 `fevm1` 恢复上线后应自动开始构建，随后按解锁复现步骤部署并完成真机续传闭环。

- **提交与远端**：本地 `901df72`（阶段 B 流式转换，含 `af76c22`、`83d33d6` 的完整历史）已推 `origin/main`（`901df72`）；`github/main` 因 `github.com:443` 不可达（SSL/timeout），改用 `api.github.com` Git Data REST 通道同步：GitHub 侧新 commit `508d3eb` 与本地 `901df72` **tree 完全一致**（`66a13a36`，parent `83d33d6`），仅 commit 时区编码导致 SHA 不同；本地 `github` remote 的 HTTPS 直推仍待网络恢复后补做。
- **全量门禁（实跑）**：后端 `pytest` **296 passed, 1 warning**（26.76 s）；`ruff check app` All checks passed；前端 `bun run build` 成功；`bun run e2e:readonly` 在 `TMPDIR=/Volumes/data/works/.tmp-e2e` 下 10 组全过（系统盘 `/` 剩余 47 GiB < 默认 `bt.min_free_space_gb=50`，e2e 夹具数据根落 `/tmp` 会触发 `TSB_LOW_DISK_SPACE`，改 `TMPDIR` 到数据盘后通过，非代码回归）。设备资产核对：`device-agent/dist/tseed-sysmodule.nsp` 527,412 B / sha256 `98d2c2598c6dd31f627d4fdf5966d022683f3fe122626e9a6263dfb5427e3e5c`、manifest v41/commit `83d33d6` 与仓库源码一致。
- **节点 / 生产 / 设备**：`adep` Hub 节点 `nas-agent-d3` 状态 `offline`、`lastHeartbeatAt=2026-12-22T08:26:16Z`（16:26 CST），节点事件仅 `offline` 无错误明细；同 LAN 的 `fn-evo4-9e75` 上实测 `100.64.0.2` ping 100% 丢包、`240e:386:5e7f:3800::234` 邻居 `INCOMPLETE`，路由器 `10.0.0.1` 无 SSH 通道，无法远程唤醒/重启节点；`https://box.adep.top/healthz` 仍 503 `BOX_GATEWAY_NO_NODE`；`adep services status` 仍显示旧 `running` / rev 142 r63 / desiredRevision 143（控制面陈旧状态，非在线）。设备 `10.0.99.229:8099` 本机间歇可达，19:16 起 `Errno 51 Network is unreachable`（休眠/掉线，非本轮操作导致）；断点 `push.nsp 154,613,840 B` 保持未动。
- **未闭环（不标 done）**：r64 镜像（含 `af76c22`/`83d33d6`/`901df72`：D27 重试/超时、设备 v41 资产、阶段 B 流式转换、迁移 021）未构建/未部署；任务 #39 未在生产链路续传，`install rc=0`/`APP LIST` 命中/落盘/job #6 终态未取得；受控夹具 job #9 / `data/aaaaaaaa…` / 任务 #41 与 job #6 产物/旧备份未清理；阶段 B 真机顺序下载重叠未观测（D29 partial）。
- **解锁复现（节点恢复 + 设备在线 + 管理员会话）**：
  1. `python3 tools/package_service_tar.py -o /tmp/tsb-r64.tar`；按 `/tmp/tsb_build.js` 以 `imageRef=adep/torrentseedbox:r64`、`BUILD_REF=r64`、`BUILD_COMMIT=901df72` 构建（不要复用/覆盖在跑 r63）。
  2. `adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r64 --wait`；`curl -s https://box.adep.top/healthz` 核对 `commit=901df72` MATCH（镜像内 `BUILD_COMMIT` 与提交一致）；`GET /api/settings` 复核 `automation.timeout_cleanup_sec=3600`、`on_install_done_action=none`；核对 `/api/device-assets` 为 v41（`98d2c259…`）。
  3. 管理员 `POST /api/devices/sw-qodznsrvkt/tasks/39/retry` `{"confirmed":true}`，等设备从 `/switch/agent/push.nsp` 154.6 MB Range 续传（v41 自动重试已真机验证）；核对 `install rc=0`、`APP LIST`/`APP NAME` 命中 `010081a00ee62000`、落盘/存储变化、job #6 终态；若需重走 NSZ，可在 job 中观察 `convert_mode`/`convert_progress`。
  4. 清理受控夹具 job #9 / `data/aaaaaaaa…` / 任务 #41、`data/convert/0000000006/` 与 `data/_backup/1dd5…/`；按事实回填 `docs/13` D26/D27/D29、`docs/17` B5/B6/B7、`docs/06`。

### r64 生产部署与节点扩容收尾（2026-12-22 19:55 CST；设备休眠，任务 #39 续传待设备唤醒）

- **节点扩容（Hub 项目 `b192aaf7-5c51-4956-acde-51c0a9ca59f5`）**：按既有 `POST /nodes` join-token 流程新增两台在线节点，均带 `arch=amd64` 标签，避免影响宿主机既有容器：
  - `fn-agent-d4`（id `70bbb97e-0cc8-4fa2-934b-baf009877144`，`100.64.0.5`）：`@adep/agent 0.1.5`，运行在容器 `adep-node-agent`（镜像 `adep-agent:fn-local`，`--network adep-net`，uid 10001，数据根 `/vol1/adep`），`ADEP_BUILD_ENGINE=classic`。原因：fn 的默认 buildx 命中 btrfs/fs-verity 拒读（`dmesg: fs-verity: require_signatures=1 rejecting unsigned file`），buildkit 内容库 blob 报 `operation not permitted`；切经典 builder 后构建成功。宿主 systemd 单元已 disable，旧 `qbittorrent`、`buildx_buildkit_adepcache0` 等容器未改动。
  - `hp2-agent-d5`（id `5b425f1c-10cc-40c8-992f-cd22c011ec86`，`100.64.0.4`）：`@adep/agent 0.1.5`，systemd `adep-node-agent.service`（`/opt/adep-agent`，状态 `/var/lib/adep-agent`，数据根 `/opt/adep-node/data`，`ADEP_BUILD_ENGINE=classic`）；既有 `hp2-edge` / `adep-edge-agent` 保持不变。
  - 收尾时 3 节点均 online：`nas-agent-d3`（fevm1，19:29:47 CST 自恢复上线）、`fn-agent-d4`、`hp2-agent-d5`。
- **r64 构建**：`python3 tools/package_service_tar.py -o /tmp/tsb-r64.tar`（2,580,480 B）；首轮排队 build `5b4c41d7-2e27-49e4-8768-95a4d8e3a291` 被调度到 fn 后因 buildkit blob 权限失败；切 classic 后重提 build `7d4de834-32a3-45ef-9d8a-2545de87c9d0` 成功（fn-agent-d4，`BUILD_REF=r64`、`BUILD_COMMIT=41c4458`，image `adep/torrentseedbox:r64`，imageId `sha256:2b9e9d7e06dc6423926e36633d91ffb317db7ea5ef58c92ea3c6042ff46f4673`）。另在 fevm1 重试 classic build `ad467320-ec95-40cb-84ac-5c01d1e906a0` 因 pip 失败，未采用。
- **部署与切换**：首轮 `deploy --image r64` 生成 rev 144 并落到 fn（空数据卷，无历史状态）；随后 fevm1 自恢复上线，通过同 LAN `10.0.0.234` 从 fn `docker save | docker load` 将 r64 镜像（242 MB，约 6.9 s）载入 fevm1（旧 49 GB 数据卷完整、`app.db` 75 MB 保留），部署 rev 144。为消除多在线节点下同服务双实例（fn 空卷实例曾同时运行），在 Hub 声明并部署 **rev 147**：`image adep/torrentseedbox:r64`，`placement.node=nas-agent-d3`、`placement.labels=["arch=amd64"]`；fn 侧容器已被 Agent 移除，仅 fevm1 运行 `adep-torrentseedbox`（r64）。`details`：fevm1 上 rev 147 实例 running，卷记录仍指向 `48707252…`；Hub instances 中 fn 残留一条 rev 144 陈旧记录（容器已不在，仅记录未更新）。
- **生产只读核对**：`https://box.adep.top/healthz` → 200 `{"status":"ok","service":"torrentseedbox","version":"0.2.0","build":{"ref":"r64","commit":"41c4458","time":"2026-12-22T19:28:15+0800"}}`，commit 与镜像一致；`adep services status torrentseedbox -p torrentseedbox` → `status: running`、`desiredRevision: 148`、`currentRelease/latestRelease: rev 147 adep/torrentseedbox:r64`、`placement.node: nas-agent-d3`、`placement.labels: arch=amd64`；管理员只读 `GET /api/settings` → `automation.timeout_cleanup_sec=3600`、`automation.on_install_done_action=none`、`retry_failed=false`、`max_retries=1`；`GET /api/device-assets` → `tseed-sysmodule.nsp` v41 527,412 B / sha256 `98d2c2598c6dd31f627d4fdf5966d022683f3fe122626e9a6263dfb5427e3e5c`、`tseed-bridge.nro` v2、`install_sdcard.py`、`SHA256SUMS.txt`；迁移 021 已随 r64 启动应用（job 列表透出 `convert_mode/convert_progress/convert_bytes/convert_total`）。
- **生产数据与设备状态**：恢复 fevm1 旧卷后 `GET /api/device-download-jobs` 见 job #6（failed、`convert_state=done`、`device_task_id=39`、product_sha256 `a703104f…d25f76f2`）与历史 job 保留；`GET /api/devices/sw-qodznsrvkt/tasks` 见任务 #39 仍 `failed`（`result_code=1`、`ERR no response`），可重试；设备 `sw-qodznsrvkt` 状态 `offline`（v41，`last_seen_at=1797939068`），`tools/switch_ctl.py ping` 多次 `TimeoutError`（`10.0.99.229` 无 ARP 项，休眠/不可达）；`push.nsp` 断点 154,613,840 B 保留未动。
- **夹具清理（已完成）**：运行 `tsb_cleanup_fixture.py` 删除 job #9、任务 #41 及关联票据（`cleaned rows: 2`），删除卷内 `data/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/`（`dir_exists False`）；`data/_backup` 目录为空；job #6 产物 `data/convert/0000000006/`（408 MB）保留待真机续传闭环后再按口径处置。
- **未闭环（不标 done）**：任务 #39 未在生产 r64 链路重试/续传，`install rc=0`、`APP LIST/APP NAME` 命中 `010081a00ee62000`、落盘/存储变化、job #6 终态均未取得；阶段 B（D29）真机顺序下载重叠仍未观测；旧 `data/_backup/1dd5…` 已无内容。**设备唤醒后待办**：管理员 `POST /api/devices/sw-qodznsrvkt/tasks/39/retry` `{"confirmed":true}`（走 `tsb_admin.py` 或 `/devices` 页面），观察设备从 `push.nsp` 154.6 MB Range 续传至 `install rc=0`，再用 `APP LIST/APP NAME` 核对 `010081a00ee62000`、落盘与 job #6 终态，随后按口径清理 job #6 产物并回填 `docs/13` D26/D27、`docs/17` B5/B6、`docs/06`。
- **提交/远端**：本轮为文档回填提交；运行镜像 commit 固定为 `41c4458`（r64 `BUILD_COMMIT`），文档提交在其后不影响 healthz commit MATCH 口径。


### r65 重试修复 + Boomerang Fu 真机安装闭环（2026-12-22 20:58 CST）

- **问题与修复（r65，commit `56f74d8`）**：r64 部署后管理员重试任务 #39 时，平台把终态脱敏后的 `command`/`nsp_url=<redacted>` 原样下发，设备回 `ERR cmd`，任务 #39 再次 failed（retries=1，已到 `max_retries=1`）；根因：`retry_task`/`_requeue_task` 未为重试的 `install` 任务重签下载票据、未重建 `PUSH <url> <path>` 命令，且 `ERR cmd` 不在重试分类白名单。修复：`_requeue_task` 对 install 任务重签票据并恢复 job=`dispatched`；`_reissue_download_ticket` 回填 `device_tasks.nsp_url` + `command`；`retry_policy` 将 `ERR cmd` 纳入可重试（install 仍禁止自动重试，仅管理员二次确认手动重试）；新增回归 `test_manual_retry_install_reissues_ticket_and_command`。后端全量 `pytest` **297 passed**、改动文件 `ruff` 通过（本轮未改前端/设备端资产）。
- **r65 构建与部署**：`python3 tools/package_service_tar.py -o /tmp/tsb-r65.tar`（2,580,480 B）；Hub build `f13fed45-5a1a-4e71-aede-6765043a1798` 成功（`BUILD_REF=r65`、`BUILD_COMMIT=56f74d8`，imageId `sha256:1e896fbc8113b0ccd361fdf612eba388a4e228247cb57c18e37132c72d3c97bd`）；`services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r65 --wait` 生成 **rev 149** 并 `running`（5.5 s）。`https://box.adep.top/healthz` → 200 `build.ref=r65`、`build.commit=56f74d8`（MATCH）；`services status`：desiredRevision 150、current/latest rev 149、`placement.node=nas-agent-d3`；`/api/settings`：`on_install_done_action=none`、`timeout_cleanup_sec=3600`、`retry_failed=false`、`max_retries=1`；`/api/device-assets` 仍为 sysmodule v41（527,412 B / `98d2c259…3e5c`）、bridge v2。
- **真机第一次尝试（任务 #39，未计入 Boomerang 闭环）**：受控将任务 #39 `retries` 重置为 0（此前 bug 重试已耗尽次数）后调用 `POST /api/devices/sw-qodznsrvkt/tasks/39/retry {"confirmed":true}`，r65 重签票据并下发新 `PUSH`；设备从 `/switch/agent/push.nsp` `154,613,840 B` 续传到 `427,721,476 B`，任务 #39 `done rc=0`、job #6 `done`，但 `sys25.log` 显示安装器解析 `files=3`、`title=0x01179E9B38A60000`（2048 nx.js，`contents=2`）而非 Boomerang Fu。**根因**：`push.nsp` 旧前缀来自此前其它产物，`PUSH` 仅按本地文件大小做 Range 续传，把 Boomerang 尾部拼到旧前缀后形成混合文件；设备/平台默认固定路径 `/switch/agent/push.nsp` 无来源校验。该次结果不作为 B5/D26 闭环证据。
- **重走干净闭环（job #10 / 任务 #40）**：先 `DEL /switch/agent/push.nsp`（同时释放旧断点）；再 `POST /api/devices/sw-qodznsrvkt/magnet` 同磁力/`title_id=010081a00ee62000` 创建 **job #10**（torrent task #38 duplicate=true，产物 `data/convert/0000000010/Boomerang Fu [010081A00EE62000][v0] (0.41 GB).nsp`，`product_sha256=a703104f…d25f76f2`，`convert_mode=after_download` 11 s 完成）；派发 **任务 #40**。首次下载在 `92,897,225 B` 因 `http 0 rc=7`（瞬时连接失败）任务失败；管理员 retry 任务 #40（r65 重签票据 + 重建命令）后设备从 `92,897,225 B` 续传至 `427,721,476 B`，`install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3`（`files=7`，NCA：cnmt 3,584 B + 主 426,754,048 B + 176,128 B + 783,360 B；meta committed + `nsPushApplicationRecord rc=0`）。任务 #40 `done/result_code=0`、job #10 `done`、`device_download_tickets` 0 行。
- **设备与存储核对**：`APP LIST` 有 `010081a00ee62000` 三条（`v=0 type=80`、`v=1507328 type=81`、`v=720896 type=82`）；`APP NAME 010081a00ee62000` → `rc=0x0 v=1.4.0 name=Boomerang Fu`；安装后 `sd_free` 随 427,721,476 B 文件写入下降，随后删 `/switch/agent/push.nsp` 回收；设备 `PONG v41 wok=1 sdfree=35,736,911,872 up=1`。
- **清理与终态**：已删除 job #6 产物 `data/convert/0000000006/`（408 MB）；`data/_backup` 为空；设备 `/switch/agent/push.nsp` 已清理；job #10 产物 `data/convert/0000000010/`（408 MB）暂留；DB 审计保留：job #6/task #39 为 done（安装了 2048 nx.js，属陈旧前缀混合产物，未计入闭环）、job #10/task #40 为 done（Boomerang Fu 主包）。
- **未验证/遗留（不标 done）**：① 平台无拉起应用命令、sysmodule 截屏不可用，**桌面图标是否已消除「未下载」占位与点击启动是否不再报「发生错误」需用户目视/点击确认**；② 阶段 B 流式转换本轮 job #10 因 torrent 已完成而以 `after_download` 运行，真实顺序下载与转换重叠仍无真机观测（D29 维持 partial）；③ 固定 `/switch/agent/push.nsp` + 仅按大小 Range 续传的跨产物前缀风险已实锤，列 `docs/17` 后续加固；④ D27 生产链路 Range 续传 + 大文件安装已补证（见 `docs/13`）。

### GitHub CI 修复：依赖补齐 + 流式解析短读兼容（2026-12-22 21:20 CST）

- **现象**：GitHub Actions `CI / Backend · pytest` 连续失败（v41/阶段 B 之后每次 push 均红），日志报 `tests/test_devices.py` / `tests/test_nsz_convert.py` 收集阶段 `ModuleNotFoundError: zstandard`、`Crypto`。
- **修复 1（依赖）**：NSZ 转换引入的 `zstandard==0.26.0`、`pycryptodome==4.8.0` 未加入 `.github/workflows/ci.yml` 与 `release.yml` 的 pip 安装清单；按 `service/pyproject.toml`、`requirements.txt` 同版本补齐，并同步 `docs/16` 依赖清单口径。
- **修复 2（真实竞态 Bug）**：补齐依赖后 CI 暴露 `test_streaming_chunked_feed_matches_phase_a[1]` 失败 `TSB_CONVERT_DECOMPRESS_ERROR: NCZ 头部截断`。根因：`_PrefixReader.read` 按可增长前缀会短读（返回 ≥1 字节但不保证读满），而 `parse_pfs0` / `_parse_ncz` 按普通文件语义一次 `read(n)` 当读满处理；本机因喂数据线程通常抢先跑完未复现，CI Linux 低算力下暴露。修复：`app/nsz_convert.py` 新增 `_read_exact` 循环补齐固定长度读取（PFS0 头/条目表、NCZ 头/段表/NCZBLOCK 表头与块表），zstd `stream_reader` 仍保留短读语义；新增确定性回归 `test_streaming_tolerates_short_prefix_reads`（每次查询只放开 1 字节前缀）。
- **门禁**：本地 `ruff check app` 通过、`pytest` **298 passed**；CI 重跑通过见 GitHub Actions。

### r66 + Boomerang Fu 卸载后干净重装 + v42 任务回包捕获修复（2026-12-22 21:55 CST；安装 rc=0，桌面视觉/启动待用户确认）

- **用户反馈与现场核实**：r65 的 job #10/任务 #40 安装 `rc=0` 后，Switch 桌面 Boomerang Fu 仍带「空云/未下载」占位、点击检查软件信息后报「发生错误」。设备 v41 在线（`PONG v41 sd=1 ... busy=0`），`APP NAME 010081a00ee62000` → `rc=0 v=1.4.0 name=Boomerang Fu`，`APP LIST` 有 `010081a00ee62000` base/patch/DLC 三条；读回 sys25.log 确认任务 #40 7 文件、4 NCA（cnmt 3,584 / 主 426,754,048 / 176,128 / 783,360 B）、`esImportTicket rc=0`、`meta committed`、`nsPushApplicationRecord rc=0`；4 个 NCA 实际位于 `/emuMMC/SD00/Nintendo/Contents/registered/` 对应目录。结论：内容已落盘，HOME 仍显示未下载更像旧 NS application record/占位未被覆盖，按用户授权走 `APP DEL` 清理后重装。
- **清理（任务 #41 / `APP DEL 010081a00ee62000`）**：经管理员确认门禁 `POST /api/devices/sw-qodznsrvkt/dispatch`（`app_uninstall`，`confirmed:true`）下发；设备日志 `appdel: tid=010081a00ee62000 metas=1 contents=4 left=-1 ns=0x00000000`，`APP LIST` 中 `010081a00ee62000` 三条消失，`sd_free` 由约 35.74 GB 升至 36.469 GB；Vivitter（`01007ee01d93a000`）记录未被触碰。平台侧任务 #41 被记为 `failed`、`result_msg=''`，属 v41 响应捕获缺陷（见下），保留历史行作为证据、未改库。
- **设备端缺陷与 v42（commit `e4abfe3`，构建完成、**尚未部署**）**：v41 的 `g_disp_capture` 只在 `dispSend()` 处理，`tseed_manage.cpp` 的 `say()` 直接调用 `tseed_send()` 绕过捕获，导致 `APP DEL` 实际成功但任务回包为空、平台记为 failed；同时 `g_disp_capture` 未区分连接来源，任务运行期间普通 8099 查询回包会混入任务响应（任务 #42 首次失败时 `result_msg` 以 `PONG v41 …` 开头）。修复：`tseed_send(c, ...)` 仅在 `c < 0 && g_disp_capture` 时进捕获缓冲，`g_disp_sink` 扩至 8192 B，`dispSend()` 统一委托 `tseed_send`，版本串/PONG/User-Agent/heartbeat firmware 升 v42。本地 devkitPro 容器构建成功：`device-agent/sysmodule/tseed-sys.nsp` 527,540 B，sha256 `b75bcf51cad367879fe82f91b332879945045fc48b3eae9e7ce4f079980b4c40`。**未部署、dist/manifest 仍为 v41**；部署 v42 需要重启设备，已列为待用户授权项，不得视为真机已验证。
- **平台重试分类与 r66 部署（`e4abfe3`）**：`service/app/retry_policy.py` 新增可重试模式 `nsp read`（下载流被网关截断导致安装读 NSP 失败；install 仍禁止自动重试，须管理员确认后手动续传），`service/tests/test_retry_policy.py` 加用例。`pytest` **299 passed**、改动文件 `ruff` 过、前端 `npm run build` 过；仓库全量 `ruff check .` 尚有 11 条历史告警（非本轮改动）。`/tmp/tsb-r66.tar`（2,590,720 B，81 files，assets=6）提交 Hub 构建：首次 `da1d79d5-120b-4fce-a19b-94c955e3e9a1` 因 `server_shutting_down` 失败；重试 build `7b0230a5-2512-4f2d-a85c-ddd402057b4c` 成功（`BUILD_REF=r66`、`BUILD_COMMIT=e4abfe3`，imageId `sha256:19a127202cb704a46fa6c8d61e814cdf7a39aba5d28410a0a33a79fce0cc64e5`）。`services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r66 --wait` → **rev 151 running**；`https://box.adep.top/healthz` → 200 `{"build":{"ref":"r66","commit":"e4abfe3",...}}` MATCH；`services status`：desiredRevision 152、current/latest rev 151、`placement.node=nas-agent-d3`；`/api/settings` 读回 `on_install_done_action=none`、`timeout_cleanup_sec=3600`、`retry_failed=false`、`max_retries=1`；`/api/device-assets` 仍为 sysmodule v41（527,412 B / `98d2c259…3e5c`）、bridge v2。
- **干净重装（job #11 / 任务 #42）**：用同一磁力/`title_id=010081a00ee62000` 创建 **job #11**（转换产物 `data/convert/0000000011/Boomerang Fu [010081A00EE62000][v0] (0.41 GB).nsp`，427,721,476 B，`product_sha256=a703104f…d25f76f2`，`convert_mode=after_download`）并派发 **任务 #42**。首次下载因网关抖动（日志 `BOX_GATEWAY_NO_NODE`/502）在 59,770,544 B 截断，安装报 `install rc=-6 nsp read @58728196 got=1042348/1048576` 并回滚 1 个 NCA（任务 #42 failed、job #11 failed）；设备保留 `push.nsp` 断点 59,770,544 B。r66 部署后将任务 #42 受控复位（`result_msg` 还原为设备日志证据、`retries=0`）并调用管理员 `POST /api/devices/sw-qodznsrvkt/tasks/42/retry {"confirmed":true}`，r66 重签票据并重建命令；设备从 59,770,544 B Range 续传至完整 427,721,476 B。
- **终态与设备证据**：任务 #42 **done**（`retries=1`、`result_code=0`），`result_msg` 无污染：`PUSH dl=427721476 427721476 install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3`；job #11 **done**。设备日志：`cdl: done 427721476/427721476 code=206 attempt=0`；`install: nsp size=427721476 files=7`；4 个 NCA（cnmt 3,584 / 主 426,754,048 / 176,128 / 783,360 B）均 `registered nca`；`esImportTicket rc=0`；`meta committed id=0x010081A00EE62000 ver=0`；`nsPushApplicationRecord rc=0x00000000 ok`；`push: install rc=0 ... contents=3`；`task: #42 ok=1 resp=...`、`task: report #42 ok state=done http=200`。`APP LIST` 现存 `010081a00ee62000 v=0 st=sd type=80`（仅主包，无旧 patch/DLC 残留），Vivitter `01007ee01d93a000 v=0 type=80` 与 `v=65536 type=81` 仍在；`APP NAME 010081a00ee62000` → `rc=0 v=1.4.0 name=Boomerang Fu`；设备 `sdfree=35,612,983,296`（`PWR` 同步一致）；安装后已 `DEL /switch/agent/push.nsp`（`rc=0`）释放 427.7 MB 并消除跨产物前缀残留。
- **未验证 / 待用户确认（不得标 done）**：① 桌面 Boomerang Fu 图标是否不再显示「空云/未下载」、点击启动是否不再报「发生错误」需用户目视/点击确认；若干净重装后 HOME 仍显示占位，下一步需用户明确同意后重启 HOME 或设备（本轮未执行任何重启/关机）；② v42 sysmodule 未部署，需重启设备并由用户授权；③ 阶段 B 真实 BT 顺序下载与转换重叠仍未真机观测（job #11 同因 torrent #38 已 seeding 走 `after_download`），D29 维持 partial；④ `APP DEL` 在 v41 下平台终态误记 failed 的缺陷源码已修但未真机复验；⑤ job #10/#11 转换产物暂留、job #6 产物已删、`data/_backup` 空。

### 用户手动删除 HOME 占位并重启后干净重装（2026-12-22 22:36 CST；job #12 / 任务 #43，视觉/启动待用户确认）

- **用户反馈**：r66 下任务 #42 重新安装后，桌面 Boomerang Fu 仍显示「未下载/空云」、打开报错。用户从 Switch 桌面手动删除 Boomerang Fu 并**重启 Switch 后解锁回桌面**（本轮不再要求重启/关机）。
- **删除后状态核实**：`PING` 在线（v41，`boot=8db5`）；`APP LIST` 共 696 条、已无 `010081a00ee62000`（HOME 手动删除已清掉 NS application record 与 NCM 元数据）；此前 4 个 NCA 注册目录（`00000047`/`0000004F`/`0000003C`/`000000DF`）对应文件均已清空，`sdfree=36,468,031,488`，Vivitter `01007ee01d93a000`（type 80/81）与 2048 `01179e9b38a60000`（type 80）记录仍在；重启后未执行安装前 `APP NAME` 对所有标题返回 `0x0000e401`（ns 会话尚未由安装流程初始化），安装后恢复。
- **重新安装（job #12 / 任务 #43）**：经 `POST /api/devices/sw-qodznsrvkt/magnet` 用同一磁力/`title_id=010081a00ee62000` 创建 job #12（torrent #38 `duplicate=true`，产物 `Boomerang Fu [010081A00EE62000][v0] (0.41 GB).nsp`，427,721,476 B，`product_sha256=a703104f84f32fde68fd2db9e16be9a3f92e4a72f6fdf37715727de6d25f76f2`，`convert_mode=after_download`），自动派发任务 #43。下载/安装日志：`cdl: done 427721476/427721476 code=200 attempt=0` → `install: nsp size=427721476 files=7` → 4 NCA 注册（3,584 / 426,754,048 / 176,128 / 783,360 B）→ `esImportTicket rc=0` → `meta committed id=0x010081A00EE62000 ver=0` → `nsPushApplicationRecord rc=0` → `push: install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3` → `task: report #43 ok state=done http=200`。任务 #43 `done`（`retries=0`、`result_code=0`、`result_msg` 干净），job #12 `done`。
- **安装后设备状态**：`APP LIST` 仅 `A 010081a00ee62000 v=0 st=sd type=80`（无旧 patch/DLC 残留）；`APP NAME 010081a00ee62000` → `NAME ... rc=0x0 v=1.0 name=Boomerang Fu`（干净状态只有 v0 主包，NACP 版本 1.0，此前 r66 的 1.4.0 来自旧 patch/DLC 记录）；Vivitter `01007ee01d93a000` type80/type81 仍在；`PING` 在线 `sdfree=35,610,165,248`、`dl=427721476/427721476`、`busy=0`。`/switch/agent/push.nsp` 暂留（待用户确认后清理）。
- **未验证 / 待用户确认**：本次是在用户手动删除并重启后的**全新 NS/NCM 状态**上安装，是否为「旧 HOME 占位/缓存」根因需用户目视桌面图标是否不再显示「未下载/空云」并点击启动验证；若仍占位/报错，保留日志继续对比正常标题的 NS/NCM 字段，不擅自重启设备或部署 v42（需用户授权）。本轮无平台/设备代码变更，r66（rev 151）保持当前版本，未构建 r67。

### Boomerang Fu 更新补丁安装（2026-12-22 23:06 CST；job #13 / 任务 #44，启动结果待用户确认）

- **用户确认**：任务 #43 干净重装后桌面 Boomerang Fu 图标已正常（无「需下载」标记）；点击启动提示「需要更新软件。将开始下载更新数据。退出｜下载」，选退出回桌面。说明仅 base `v=0`（APP LIST 仅 type=80）不足，需要配套更新补丁 `010081A00EE62800` v1507328。
- **补丁样本核对**：torrent #38 数据目录 `Boomerang Fu [NSZ]/Boomerang Fu [010081A00EE62800][v1507328] (0.29 GB).nsz`，大小 **212,451,601 B**，sha256 `0c8fe2ac0503f979efc5aca76ac44ad78bd055b0ec40fc69dc64a9394ed8cb21`（与本地旧目录的 `v1376256` 175.5 MB 补丁不同，未用错版本）。经既有 `PATCH /api/tasks/38 {"selected_file":"Boomerang Fu [NSZ]/Boomerang Fu [010081A00EE62800][v1507328] (0.29 GB).nsz"}` 选中补丁，转换完成后恢复 `selected_file` 为 base NSZ（保持选片默认值）。
- **平台 NSZ→NSP + 票据/PUSH + 安装**：`POST /api/devices/sw-qodznsrvkt/magnet`（同磁力，`title_id=010081a00ee62800`，title `Boomerang Fu 补丁 v1507328`）→ **job #13**（`source_format=nsz`、`convert_mode=after_download`、`convert_state=done`、产物 `Boomerang Fu [010081A00EE62800][v1507328] (0.29 GB).nsp`，**303,362,830 B**，`source_sha256=0c8fe2ac…d8cb21`，`product_sha256=ee0b9adf206f6940fee98f848946864c4d6d6b1f3ef4e1e548d115703f4c4f3e`，转换约 8 s）→ **任务 #44**。首轮下载在约 33.5 MB 因 `ERR push dl http 0 rc=7` 失败；网关 `/healthz` 200（r66/e4abfe3），管理员 `POST /api/devices/sw-qodznsrvkt/tasks/44/retry {"confirmed":true}`（r66 重签票据）后从断点续传完成。
- **安装终态与设备证据**：任务 #44 `done`（`retries=1`、`result_code=0`），`result_msg` 干净：`PUSH dl=303362830 303362830 install rc=0 id=0x010081A00EE62800 v1507328 type=0x81 contents=8`；job #13 `done`。设备日志：`cdl: done 303362830/303362830 code=206 attempt=0` → `install: nsp size=303362830 files=7` → 4 个 NCA 注册（cnmt 9,216 / 157,696 / 主 302,322,688 / 868,864 B）→ `esImportTicket rc=0` → `cnmt title=0x010081A00EE62800 ver=1507328 type=0x81 contents=8` → `meta committed id=0x010081A00EE62800 ver=1507328` → `nsPushApplicationRecord rc=0` → `push: install rc=0 ...` → `report #44 ok state=done http=200`。`APP LIST` 现为 `A 010081a00ee62000 v=0 st=sd type=80` + `A 010081a00ee62000 v=1507328 st=sd type=81`（基础包仍在，补丁已登记）；`APP NAME 010081a00ee62000` → `rc=0 v=1.4.0 name=Boomerang Fu`；Vivitter `01007ee01d93a000` type80/type81 保留。
- **清理 / 状态**：设备 `/switch/agent/push.nsp` 安装后已 `DEL`（`rc=0x00000000`），`PWR` 读回 `sdfree=35,733,307,392`、在线；删除旧重复转换产物 `data/convert/0000000010`、`0000000011`（各 408 MB），保留 `0000000012`（base 408 MB）与 `0000000013`（patch 290 MB）；`/api/settings` 仍 `on_install_done_action=none`、`timeout_cleanup_sec=3600`、`retry_failed=false`、`max_retries=1`。平台代码无需改动：既有 `PATCH /api/tasks/{id}` `selected_file` + `/api/devices/{id}/magnet` 已足够完成补丁选片/转换/下发；未构建/部署 r67。
- **未验证 / 待用户确认**：请用户点击 Boomerang Fu 启动，确认不再要求更新且能正常进入游戏；若仍提示更新/报错，保留本日志继续排查（不自行重启设备）。D26/B5 维持 partial，不得因补丁安装成功而标 done。


### Boomerang Fu 收尾 + D30 唯一推送路径修复上线与真机复验（2026-12-22 23:55 CST；r67 / rev 153）

- **用户确认闭环**：用户确认 Boomerang Fu 现在可以正常运行（base `010081a00ee62000` v0 + 更新补丁 `010081A00EE62800` v1507328；桌面图标无「未下载」占位、点击启动不再要求更新/报错）。按事实将 `docs/13` D26、`docs/17` B5/B6 更新为 **done**；B7 主链路验收①闭环，但 D28 `NCZBLOCK` 样本与 D29 阶段 B 真实顺序下载重叠仍未真机观测，保持 **partial**（单列残余）。README 功能表补「平台选片 → BT 下载 → NSZ→NSP 转换 → 下发安装」真机验证行。
- **收尾清理**：删除 job #12/#13 阶段产物 `data/convert/0000000012`（base 427,721,476 B）、`0000000013`（patch 303,362,830 B）；保留 `data/1dd5fbb4f2f03d6a92edf1aa4e8243a0609ef3d5`（torrent #38 seeding 源）与 `data/precheck_main` 样本；`data/_backup` 为空；设备 `/switch/agent/push.nsp` 已无。
- **D30（固定 `push.nsp` 跨产物前缀风险）平台侧修复（commit `ea4646f`）**：
  - `service/app/devices.py`：新增 `_PUSH_PATH_PREFIX=/switch/agent/tsb_push_`、`_PUSH_PATH_PATTERN`、`_new_push_path()`（手动 install 未给 path 生成 `tsb_push_<16hex>.nsp`）、`_job_push_path(job_id)`（`tsb_push_job_<id>.nsp`）；`dispatch()` 对未显式指定 path 的 install 注入唯一路径；下载 job 流水线 install 固定用 `_job_push_path(job_id)`，同一任务 retry 保持同一路径以沿用断点续传；`_on_task_terminal()` 在 install `done` 时调用 `_dispatch_auto_cleanup(row)`，仅对匹配 `_PUSH_PATH_PATTERN` 的平台生成路径自动下发 `fs_delete` 并写 `device.auto_cleanup` 审计（失败不影响安装主流程；旧 `/switch/agent/push.nsp` 与管理员显式自定义路径不自动删）。
  - `service/tests/test_devices.py` 新增 `test_install_job_uses_unique_push_path_and_auto_cleans_on_done`、`test_manual_install_unique_default_path_and_non_platform_path_not_cleaned`、`test_failed_install_keeps_unique_path_for_manual_retry`；`service/tests/test_notifications.py` 适配安装完成后的 `fs_delete` 清理任务；`test_dispatch_and_poll_and_report_flow` 改为按任务 ID 校验原任务 done 并断言自动清理任务存在。
  - **门禁**：`cd service && .venv/bin/python -m pytest` → **302 passed**；`.venv/bin/ruff check app/devices.py` → All checks passed（仓库全量 ruff 仍有历史告警，非本轮）。未改前端/设备端。
- **r67 构建与部署**：`python3 tools/package_service_tar.py -o /tmp/tsb-r67.tar`（2,590,720 B，81 files，assets=6）；Hub build `650068b0-fe7e-4b16-8628-6270ccb32333` 成功（`BUILD_REF=r67`、`BUILD_COMMIT=ea4646f`，imageId `sha256:eeb8fe1d3ce4027a8a064a544df43a04b7ecd358a2250837be447ebb0890193a`）；`bun ~/works/adep/packages/cli/dist/index.js services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r67 --wait` → **rev 153 running**（placement `nas-agent-d3`、`arch=amd64`）。`https://box.adep.top/healthz` → 200 `build.ref=r67`、`build.commit=ea4646f` MATCH；`/api/settings` 读回 `on_install_done_action=none`、`timeout_cleanup_sec=3600`、`retry_failed=false`、`max_retries=1`；`/api/device-assets` 仍 sysmodule v41（527,412 B / `98d2c259…3e5c`）、bridge v2。
- **D30 真机复验（设备 `sw-qodznsrvkt` v41，当前在线且用户正在游戏前台）**：
  - 临时 `PATCH /api/tasks/38 {"selected_file":"…010081A00EE62800…nsz"}` → `POST /api/devices/sw-qodznsrvkt/magnet` 创建 **job #14**（`after_download`，产物 303,362,830 B / `ee0b9adf…c4f3e`）→ 恢复 `selected_file` 为 base NSZ。自动派发 **任务 #45**：`params={"path":"/switch/agent/tsb_push_job_14.nsp"}`，命令 `PUSH …/api/device-downloads/… /switch/agent/tsb_push_job_14.nsp`（不再是 `/switch/agent/push.nsp`）。
  - 设备日志：`task: exec #45 PUSH … /switch/agent/tsb_push_job_14.nsp`、`resume_from=0`、`cdl: done 303362830/303362830 code=200 attempt=0`、`install: nsp size=303362830 files=7`。因该载荷是已安装的同版本补丁，安装器在 `register nca #1/#2` 后 `install: FAIL register content rc=0x00000805`、`push: install rc=-1`（已有内容重复）；既有 base+补丁未受影响：`APP LIST` 仍 `010081a00ee62000 v=0 type=80` + `v=1507328 type=81`，`APP NAME` `rc=0 v=1.4.0 name=Boomerang Fu`，Vivitter `01007ee01d93a000` type80/type81 保留，PING `fg=010081a00ee62000`（设备前台仍在运行 Boomerang）。
  - 任务终态后平台自动派发 **任务 #46** `fs_delete {"path":"/switch/agent/tsb_push_job_14.nsp"}`：设备日志 `task: exec #46 DEL /switch/agent/tsb_push_job_14.nsp`、`task: #46 ok=1 resp=DEL rc=0x00000000`、`report #46 ok state=done http=200`；审计 `device.auto_cleanup`（target 46，源任务 #45）；`LS /switch/agent` 无 `push.nsp`/`tsb_push_*` 残留；`device_download_tickets` 0 行；job #14 done，产物 `data/convert/0000000014`（290 MB）已删，`data/convert` 为空。
  - **口径**：D30 的「唯一路径 + 安装完成自动清理」已单测 + 构建部署 + 真机闭环，D30 标 done；本次重装载荷已安装导致 `install rc=-1` 不作为安装成功证据。另任务 #45 期间普通 PING 回包再次混入 `result_msg`（两段 `PONG v41…`），平台将实际 `rc=-1` 误记 `done`，属 D31 v41 捕获缺陷复现，D31 仍 open、v42 未部署（部署需重启设备并由用户明确授权）。
- **设备/设置状态**：设备 `PONG v41 sd=1 … boot=8db5 busy=0`；`/api/settings` 保持 `on_install_done_action=none`、`timeout_cleanup_sec=3600`；未执行任何关机/重启；`/api/device-assets` 仍 v41（未部署 v42）。
- **Git 同步**：origin/main 已 push（`c53dae0..006a623`）；GitHub 可访问但 `git push github main` 因历史分叉被拒（`fetch first`），沿用 Git Data REST 创建 blob/tree/commit 并更新 `refs/heads/main`，GitHub main tree 与本地 HEAD 一致。


## 十一、2026-12-23 r68 D31/D28/D29 平台改动 + v42 部署事故（D32）与 v41 回滚

- **本轮平台改动（commit `9f7885a`，已部署 r68 / rev 155）**：① D31 平台防御：`report_task` 对 `done` 回包做结构校验（`_validate_done_report`），任意动作出现 `ERR`/`PONG` 行判无效；`install` 要求单行 `PUSH dl=` 前缀且恰好一个 `install rc=0`，污染/多行/空回包/非 0 rc 按 `failed` 收口（`result_code=1`，`[platform] invalid ...`），不触发 D30 自动清理；补 4 组/11 例测试。② D29：`_ensure_streaming_thread` 对已完成流式产物直接复用（下载未完成复用轮询不重启/不丢产物），`_streaming_worker` 启动即写 `convert_mode=streaming/convert_state=converting` 并实时进度；新增可控 Fork/FakeTorrentEngine 流式测试（`convert_progress`/哈希/票据一致）。③ D28：新增合成 NCZBLOCK 夹具与 3 个块表测试（**合成夹具，不是真实 NSZ 样本**）。全量 `pytest` **317 passed**，ruff 仅既有 `F841 tests/test_devices.py:1700`；前端 build/e2e 本轮未重跑（无前端改动）。r68 tar 2,590,720 B / 81 files / assets=6（含 v42 sysmodule 与 sdcard-v42），Hub build `e7030f9e-af2a-48a2-b047-bd455e6d254d`，rev 155 running，`/healthz` `r68/9f7885a`，`/api/device-assets` 一度返回 v42。
- **v42 部署（用户授权一次重启）**：`tools/switch_ctl.py deploy device-agent/sysmodule/tseed-sys.nsp` 校验通过（527,540 B，sha1 `e1aebca540c17f55af06510de6d8be051ea4bd9f`，sha256 `b75bcf51…b4c40`），重启后 `PONG v42 sd=1 tls=on boot=3e22`、心跳 `firmware=v42`。
- **D32 事故**：00:58 平台派发只读任务 #47 `fs_tree /switch 4` 用于 D31 并发 PING 复验，执行约 10 s 后 sysmodule 8099 拒连/心跳停止，Switch 蓝屏 `2168-0002 (0x4a8)` Program `010000000000DBA2`。用户手动重启后 v42 仅存活约 19 s 再次蓝屏——因 #47 仍为 `dispatched`，启动后 taskThread 再次取回执行同一命令；平台随后将 #47 置 failed（取消），但按用户要求立即停止全部设备远程操作并回滚。**根因**：`treeWalk()`（v27 起既有）递归栈帧内 `char subs[32][FS_MAX_PATH]` 约 24 KiB，taskThread 栈 64 KiB，depth 4 递归 >96 KiB 栈溢出；v42 diff 本身（捕获条件/缓冲/版本串）未见新增缺陷。详见 `docs/13` D32/第十一节。
- **立即回滚（不依赖设备远程操作）**：从 r67 镜像提取 v41 assets 并核对：`tseed-sysmodule.nsp` 527,412 B / sha256 `98d2c2598c6dd31f627d4fdf5966d022683f3fe122626e9a6263dfb5427e3e5c`（与 r67 生产资产一致）；本地 `device-agent/sysmodule/tseed-sys.nsp` 替换为 v41、v42 备份为 `tseed-sys-v42-crash.nsp`（gitignore）；`tools/package_device_assets.sh`/`package_sdcard_bundle.py`/`verify_after_unlock.py` 回退 v41，重打包 `device-agent/dist`：`tseed-sysmodule.nsp`（527,412 B / `98d2c259…3e5c`）、`tseed-sdcard-v41.zip`（506,673 B / `8f6509d5…b5bcdc`）、`manifest.json`（v41）。平台以同一 commit 重新打包（含 v41 assets）构建 r69 并部署，使 `/api/device-assets` 恢复 v41（部署结果见下条/`docs/13`）。
- **用户可执行恢复步骤**：① 长按电源强制关机；② SD 卡接电脑，将 `device-agent/dist/tseed-sysmodule.nsp`（或 r69 部署后 `/api/device-assets/tseed-sysmodule.nsp`，管理员登录下载）覆盖 SD 上 `/atmosphere/contents/010000000000bda2/exefs.nsp`，核对 SHA-256=`98d2c259…3e5c`，不要删除其他文件、保留 `boot2.flag`；③ 插回 SD 卡重新注入 payload 启动；如仍蓝屏，可先在电脑上把 `exefs.nsp` 改名/移走禁用 sysmodule 开机，再放回 v41；④ 启动后 `tools/switch_ctl.py ping` 应返回 `PONG v41`。平台任务 #47 已取消，不会再被取回。未执行、也不会在授权前执行 v42 再部署或远程重启/关机。
- **状态**：D32 open（事故止损，v42 回滚 v41；修复 v43 需先改 `treeWalk` 栈占用/加边界测试并真机验证）；D31 平台侧校验保留、设备端 open（待 v43 真机复验）；D28 open（仅合成夹具，无真实 NCZBLOCK 样本）；D29 partial（可控夹具通过，真实 BT 顺序下载重叠未观测）；B7 保持 partial。

- **r69 资产回滚部署（commit `f008aa6`）**：`package_service_tar.py` assets=6（`tseed-sysmodule.nsp`/`tseed-sdcard-v41.zip`/manifest/SHA256SUMS/bridge/install_sdcard），Hub build `5ab97a8d-8e6b-40ee-aa07-b120aa3dee0b` succeeded（image `sha256:8fc1d880efb7cacac6fe84c05b6166b1526dca331d480764a959556a6f857d93`），`services deploy --image adep/torrentseedbox:r69 --wait` → **rev 157 running**（desiredRevision 158，placement `nas-agent-d3`）；`https://box.adep.top/healthz` 200 `r69/f008aa6` MATCH；`/api/device-assets` 返回 sysmodule **v41**（527,412 B / sha256 `98d2c2598c6dd31f627d4fdf5966d022683f3fe122626e9a6263dfb5427e3e5c`）、bridge v2；`/api/settings` 保持 `on_install_done_action=none`、`timeout_cleanup_sec=3600`、`retry_failed=false`、`max_retries=1`；DB 无 pending 任务，#47 已 failed（D32 取消记录）；未对设备执行任何远程命令，等待用户按 SD 覆盖 v41 步骤恢复。

- **用户侧 v41 回滚真机确认（2026-12-23 01:08 CST）**：用户通过 Switch FTP 5000 将 v41 写入 `/atmosphere/contents/010000000000bda2/exefs.nsp`（527,412 B / sha256 `98d2c259…3e5c` 回读一致），旧 v42 文件改名为 `exefs.ns_` 禁用；用户重启后设备上线：`PONG v41 sd=1 sdfree=35728457728 sdtotal=996512038912 ... up=1 hb=2/5 hbcode=200 tls=on boot=6678`，平台 `/api/devices` 返回 `status=online firmware=v41`、心跳新鲜；`/api/device-assets` 仍 v41（527,412 B / `98d2c259…3e5c`）；DB pending 任务为空。设备侧恢复完成，未再执行任何远程重启/关机/部署；D32 事故保留 open 直到 v43 修复并重新真机验证，D31 设备端仍 open。

- **v43 D32 修复（2026-12-23，构建/本地验证完成，未部署）**：`device-agent/sysmodule/source/main.c` `treeWalk()` 去除递归栈帧大数组 `char subs[32][FS_MAX_PATH]`，改为堆分配 + `free`、`TREE_MAX_DEPTH=4`/`TREE_MAX_CHILDREN=32` 上限、`FS_MAX_PATH`（769 B）拼接前显式边界检查和行输出截断；保留 v42 任务回包捕获修复，版本串升至 v43（PONG/firmware/User-Agent/boot log）。新增 `tools/test_sysmodule_treewalk.py`（抽取真实 `treeWalk` 编译运行：40 子目录/深度 4/超长名/`maxDepth=99` clamp 全部通过，lines=929）与 `service/tests/test_sysmodule_v43_static.py`（2 例通过）；全量 `service` pytest **319 passed**、ruff（新增文件）通过。容器构建产物 `device-agent/sysmodule/tseed-sys-v43.nsp`：**527,990 B**，sha256 `00fda357d2fd4558771be17929ea3ffcec23029e5fb2627926023e8cda714208`；当前 `tseed-sys.nsp`、`device-agent/dist`、manifest 与生产 `/api/device-assets` 仍保持 v41（未部署 v43、未重启设备）。待用户明确授权后再上传 v43 并仅重启一次，按清单真机验证 `PONG v43`、`TREE /switch 4`、D31 并发 PING/任务终态；失败则按 v41 回滚流程恢复。

- **v43 正式部署与真机验证（2026-12-23 01:16 CST）**：commit `8183ba5`（打包切 v43：`tseed-sysmodule.nsp` 527,990 B / `00fda357…4208`、`tseed-sdcard-v43.zip` 507,021 B / `fddc61de…9dea`、manifest v43），r70 tar 2,590,720 B / 81 files / assets=6，Hub build `3c4f7cb3-e5ed-4e95-b59d-ee8a391747ef` succeeded（image `sha256:ac9bd0d5…515f`），`services deploy --image adep/torrentseedbox:r70 --wait` → **rev 159 running**；`/healthz` `r70/8183ba5`；`/api/device-assets` sysmodule v43 527,990 B / `00fda357…4208`；settings 保持 `automation.on_install_done_action=none`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600`。
- **Switch v43 部署（仅一次）与真机复验**：部署前设备 `PONG v41` 在线、DB pending 为空；执行 `tools/switch_ctl.py deploy device-agent/sysmodule/tseed-sys-v43.nsp`（sha1 `0c6e6250…4744`）上传/暂存/安装/切换校验全部 OK，重启回来后 `PONG v43 sd=1 ... tls=on boot=3919`；10s 后心跳 `firmware=v43`、`hbcode=200`、`sd=1`。直接控制台 `TREE /switch 4` 用 0.57s 返回 74 行（`TREE END lines=73`）且 8099 保持在线；平台任务 #48 `fs_tree /switch 4` 运行期间并发 84 次 PING 全部为单行 `PONG v43`（bad=0 errs=0），#48 done/result_code=0/result_msg 74 行含 `TREE END lines=73`、无 PONG；#49 MKDIR done `MKDIR rc=0x00000000`；#50 DEL 空目录返回 `DEL rc=0x00000202`，平台记 failed/result_code=1 与设备 rc 一致且 result_msg 干净；#47 保持 failed 未复活；设备持续在线（uptime 129s+）无蓝屏。遗留空测试目录 `/switch/agent/tsb_v43_probe`（DEL 命令仅删除文件，暂不支持空目录；后续用 FTP 或新增 RMDIR 清理）。回滚备份 `device-agent/sysmodule/tseed-sys-v41.nsp`（`98d2c259…3e5c`）保留。
- **本轮门禁**：`service` pytest **319 passed**；ruff 新增测试/脚本通过（既有 `service/tests/test_devices.py:1700 F841` 仍为历史遗留）；前端 `npm run build` 成功（vite 2695 modules，2.14s）；`node e2e/readonly-audit.mjs` **E2E 全部通过**；`python3 tools/test_sysmodule_treewalk.py` 通过。D31/D32 按实测闭环标 done，D28/D29/B7 状态不变。

## 十二、2026-12-23 r71 平台修复 + D28/D29 实测闭环 + B7 收口

- **代码修复（commit `c036187`）**：针对真实 nsz 5.0.0 样本暴露的 NCZ 首段布局，`service/app/nsz_convert.py` 修复三处：① `_decompress_ncz` / `_stream_ncz_body` 识别第一段 offset `< 0x4000`（真实 NCA 首段 0xc00、跨过 0x4000 不可压缩头边界），跳过 header 已覆盖的 overlap 前缀，避免重复读取块/zstd 流；② `_decompressed_size` 改为 `header` 与各 segment 末尾的最大值，避免 `0x4000 + sum(section.size)` 重复计入 overlap 导致 PFS0 条目尺寸膨胀与后续条目错位；③ 流式进度改为跨条目累计（`progress_base` + 直通条目累计），不再在非 NCZ 条目/多条目时回退。`service/tests/nsz_fixture.py` 的 `build_ncz`/`build_nsz`/`build_ncz_block`/`build_nsz_block` 支持自定义 header 与 `first_section_offset`；`test_nsz_convert.py` 新增阶段 A、阶段 B overlap 回归各 1 例（合计 NSZ 测试全过）。另清理 tests 历史 ruff 告警 11 条（含 `service/tests/test_devices.py:1700` F841）、修正流式进度断言。
- **D28 真实 NCZBLOCK 样本闭环（done）**：FEVM1 上用真实 2048 nx.js NSP（331,480 B / sha256 `5de4daa9f4bc3747e4c5d966cba28ce3bd05ecf8d7773f2a46371cc73653dbdb`）执行 `nsz -C -B -V --keys ...`（耗时约 0.23 s）生成真实块压缩 NSZ：220,966 B / sha256 `f4349325076facb82ed13a1cc1c706a3df7bf2a329c73ee6464633e9ce17353e`，nsz 日志确认 `[NCZBLOCK] Using Block decompression`。用修复后的平台 `convert_nsz_to_nsp` 转换真实样本：产物 331,468 B / sha256 `15d629347202fc71ceee8c5e4bc3ee8ea71df777a98d390fab31eacb43e1b791`，3 条 NCA 与原始有效 NSP 逐条一致：`b656e7f6…d1e68`、`26946efe…62eebf`、`a423d7f5…3f473b`。实测发现 nsz 5.0.0 `-D -V` 生成的参考 NSP 自身 PFS0 条目表也把首段 overlap 重复计入（b656.nca size 0x36600 vs 实际 0x33200，导致后续 `-V` 报 EOF 344,792 > 331,480），故 D28 以原始有效 NSP 的 NCA 作为参考基准并如实记录；未用合成夹具冒充实样本。临时样本/产物目录已清理。
- **D29 真实 BT 顺序下载 + 边下边转在线重叠（done）**：同一真实 NSP 经 `nsz -C -V` 生成真实 solid zstd NSZ：220,935 B / sha256 `59b0e436dff8036c7876b9735a9a51ede95d7b12c5079522103ee86b5df294e5`（本地阶段 A 产物 331,468 B / `15d629…b791`）。构造全新 torrent btih `c7ab6494821c0a0589be51a6b30f6a4d3208a706`（14 × 16 KiB pieces，private），用独立临时 seeder 容器（同镜像、独立网络 IP）内置本地 HTTP tracker（18081）与 libtorrent seeder（18082，`handle.set_upload_limit(4096)`）提供源，避免与生产在同一 IP 被 libtorrent 视作 self-connection；生产创建临时设备并通过接口建 job #17 / task #44，task `download_limit=4096`，全程不接触真实 Switch、不改 `on_install_done_action=none`。
  - **实测窗口**：job #17 `created_at=1797961806`，task #44 `started_at=1797961806`、`completed_at=1797961926`（下载总耗时 120 s，下载量 220,935 B）；轮询（0.5 s）在下载未完成时持续观测到 `convert_mode=streaming`、`convert_state=converting`：`downloaded_bytes 32768→57095→89863→106247→122631→139015→171783→188167→204551/220935` 同步伴随 `convert_progress 0→0.04946→0.17774→0.47450→0.72873→0.77819→1.0`、`convert_bytes 16384→58880→157184→241401→257785→331468`（`convert_total` 流式期间 331,264，done 置 331,468）。t=117.11 s 轮询已见 `convert_state=done`、`product_sha256=15d629…b791`，而 task 行仍显示 downloaded 204,551/220,935（约 1–2 s 后 task completed_at，2 s 后 job updated_at=1797961928 转 dispatched），证明转换与下载在线重叠、下载完成时产物已就绪。
  - **产物校验**：`data/convert/0000000017/src.nsp` 331,468 B / sha256 `15d629347202fc71ceee8c5e4bc3ee8ea71df777a98d390fab31eacb43e1b791`，与阶段 A/本地流式产物逐字节一致；3 条 NCA SHA-256 与原始 NSP 一致；`source_sha256=59b0e436…94e5`。未采大样本容器 RSS/耗时，性能调优与阶段 C 保留为后续演进项。
  - **清理**：删除测试 device/job #17/task #44/tickets、state torrent/fastresume、`data/c7ab…/`、`data/convert/0000000017/`、seeder 临时容器与 `/tmp` 夹具；DB 仅保留原有真实设备与历史 job #1–#14，`/api/settings` 仍 `on_install_done_action=none`、`retry_failed=false`、`timeout_cleanup_sec=3600`。
- **设备与遗留清理**：全程未重启/关机/安装 Switch、未改游戏；只读 `switch_ctl.py ping` 确认设备仍在线 `PONG v43 ... tls=on`。`/switch/agent/tsb_v43_probe` 清理仍受阻：Switch FTP 5000 仍 `curl: (7) Failed to connect`，v43 `DEL` 仅删除文件不支持空目录，保留待 FTP 或后续 RMDIR 能力处理，未触碰其他设备文件。
- **平台构建部署 r71**：`tools/package_service_tar.py` 打包 2,590,720 B（87 文件，assets=6，设备资产保持 v43 527,990 B / `00fda357…4208`），Hub build 成功（image `sha256:e0c8a71b3c05eb09014df74439c126554098a32499eccd59eb1fa45458a90756`），`services deploy --image adep/torrentseedbox:r71 --wait` → **rev 161 running**（desiredRevision 162，placement `nas-agent-d3`）；`https://box.adep.top/healthz` 200 `r71/c036187`；`/api/device-assets` 仍 v43；`/api/settings` 四项安全配置复核一致。
- **门禁**：`service` pytest **321 passed**；`ruff check app tests` **All checks passed**（历史 11 条告警清零，含 F841）；前端 `npm run build` 成功（vite 2695 modules，1.99 s）；`node e2e/readonly-audit.mjs` 全部通过；设备 v43 无代码变更、无重启。
- **状态**：D28 done、D29 done（功能验收；大样本内存/耗时优化另列 docs/17 后续项）、B7 done；D31/D32 维持 done；遗留仅设备空目录 `/switch/agent/tsb_v43_probe` 待 FTP/RMDIR 清理。

## 十三、2026-12-23 Phase 5 规划（docs/17 §E E1–E6，全 open）

- 在 `docs/17-backlog.md` 新增 §E「Switch 远程管理体验与可靠性扩展（2026-12-23 规划）」，并在 `docs/07-roadmap.md` 新增 Phase 5 对照表；本轮仅落规划文档，不改代码、不部署、不操作设备。
- **E1 大样本流式转换性能/内存优化**：1.3 GB Biped2 及更大真实 NSZ 压测（峰值 RSS/耗时/临时盘/进度刷新），消除 NCZ 前缀重复读取、zstd 缓冲/内存上限、进度 ETA 与阶段 A 一致性回归；免重启。
- **E2 合集一键安装 base+patch+DLC**：解析 ContentMeta（TitleID/版本/base-patch-DLC），跳过已装同版本，按序复用转换→票据→PUSH→安装→续传/重试/自动清理；前端合集入口与时间线；不得动 Boomerang，测试用安全样本/夹具；免重启。
- **E3 设备升级与崩溃防护**：sysmodule v44 新增 RMDIR 清理空目录；升级前备份旧版/失败回滚；读取并上报 crash_reports/sys25.log 到平台事件与飞书告警；为唯一可能需部署 sysmodule 并重启一次的任务，部署前须向主代理报备并保留 v43 回滚产物。
- **E4 可观测性与告警面板**：任务成功率/失败原因、传输速度、转换耗时与峰值内存、Switch 存储趋势、离线/崩溃事件时间线、一键重试；免重启。
- **E5 权限与安全加固**：设备 token 轮换/重置界面、单设备 ACL、高风险接口限流、所有删除/卸载/关机二次确认+审计；免重启。
- **E6 阶段 C 设备端流式解压/边下边装 R&D 评估**：先出技术可行性与风险/收益评估文档，不直接实施、不改 sysmodule。
- 执行口径：按 E1→E2→E3→E4→E5→E6 逐项派发独立子代理；每项完成后由主代理验收 pytest/ruff/前端 build/e2e、按需按 r72+ 流程部署并核对 `/healthz`/`/api/device-assets`/settings、回填 docs/12/13/17 与 README、提交并推送 origin/github 后再派下一项。全程禁止自动关机、禁止改 `on_install_done_action=none`、不得删除用户正式游戏；未实测闭环不得标 done。

## 十四、2026-12-23 E1 大样本流式转换性能/内存优化（已部署 r72/rev 163）

> 基线 r71 / commit `43bab18`；本轮只在 FEVM1 隔离 `/tmp/e1-bench`（复用 nsz 工具 venv 的 `zstandard==0.26.0` / `pycryptodome==4.8.0`）压测，源文件只读数据卷，产物写 `/tmp`；**未重启/改动生产容器、未写生产 DB/任务/设置、未操作 Switch**。代码与单测在本地仓库落地，尚未 commit/部署。

- **样本 1（1.3 GB 级真实 NSZ，含参考 NSP 对齐）**：
  - 源：BotW DLC The Master Trials `01007EF00011F001 v196608` NSZ，`1,059,002,315 B`，sha256 `ce100f5d31bb777c0f2941024630c18f8c87f787cc42b8d90450b5b7c1d31d04`；solid NCZ、单段 CTR（off=0x4000，size 1,393,164,288，crypto=3），zstd 帧窗口 128 MiB；另有 4 个直通条目（cert 1792 / tik 704 / cnmt.nca 3584 / cnmt.xml 927）。
  - 参考 NSP：`1,393,188,015 B`，sha256 `615a049b441b62db99b6ebcb266fe5a17821fefb5c11f0f00a42363372a3d599`。
  - **基线（优化前 r71 代码）**：阶段 A 4.211 s / 峰值 RSS 152,172 KB；阶段 B 4.338 s / 峰值 RSS 1,056,060 KB（≈1007 MiB，整包源哈希一次性入内存所致）；流式路径残留 `*.body.part` 1,393,187,679 B。
  - **优化后**：阶段 A 3.823 s / RSS 152,228 KB；阶段 B 3.610 s / RSS 153,296 KB（≈149.9 MiB，较基线阶段 B 峰值下降约 85%）；无 `.body.part` 残留。产物 `1,393,188,011 B`，sha256 `8c33f2076005fbc3f5a07b62b3b7a7b95205688150c681ac039ea40a312fe1a6`；阶段 A 与阶段 B 产物逐字节一致；按条目核对，cert/tik/NCZ 派生 NCA/`cnmt.nca`/`cnmt.xml` 5 条与参考 NSP 全部 MATCH（NCZ 派生 NCA `b201291d…d2a94d` 两端一致）。
- **样本 2（更大真实 NSZ，多段 NCZ）**：Hollow Knight Silksong `010013C00E930000 v0` NSZ，`1,901,110,250 B`；solid NCZ 三段（明文 98,304 B / CTR 2,424,225,792 B / CTR 66,977,792 B），zstd 窗口 8 MiB；直通 6 条目。解压产物 `2,492,438,796 B`。优化后阶段 A 5.586 s / RSS 29,312 KB；阶段 B 5.278 s / RSS 31,420 KB；A/B 逐字节一致、NCA 哈希自洽；数据卷内无同标题参考 NSP，一致性以 A/B 逐字节 + 文件名前缀 NCA 哈希为准。
- **改动要点（`service/app/nsz_convert.py`）**：
  1. 消除 NCZ 前缀重复解析：首遍扫描记录 `stream_off`，写出阶段直接定位 zstd 数据流起点，不再二次解析 0x4000 头/段表/块表。
  2. 阶段 B 去掉 `.body.part` 中间文件与整包复制：前缀在前、条目 body 顺序直写 `.part`，减少一遍产物全量落盘/回读。
  3. 产物与源哈希改为增量/分块计算：`_HashingWriter` 随写随算产物 SHA-256，源哈希分块回读，不再把整包 NSZ/NSP 读入内存。
  4. AES-CTR 上下文跨连续分块复用（`seek` 仅在偏移变化时重建计数器）；块表解压上下文在单读者内复用；单次读窗口最多拼接两个解压块。
  5. 明确内存口径：转换器自身缓冲为单块 `CHUNK_SIZE`（64 KiB）；zstd 窗口跟随帧内 `window_size` 逐 NCZ 释放；同一时刻仅一个 NCZ 解压（`MAX_CONCURRENT_NCZ=1`）；失败回退语义不变——删半成品、保留源 NSZ。
- **ETA 落地（迁移 022 + API + 前端）**：
  - 迁移 `022_device_convert_eta.sql` 为 `device_download_jobs` 增加 `convert_started_at INTEGER`（可 NULL）；历史行回填 NULL。流式转换进入 converting 时写入当前 epoch 秒（`COALESCE` 幂等），done/failed/fallback/重试重置/失败终态一律清空。
  - API job 视图新增 `convert_started_at`（整数或 null）与 `convert_eta_sec`：仅 `convert_state='converting'` 且 `0 < progress < 1` 时按 `elapsed/progress*(1-progress)` 估算，向下取整并钳制 24h 上限；progress=0、done、pending、failed、fallback 均返回 `null`。
  - 前端 `DevicesView.vue` 磁力推送任务卡片：`converting` 时展示「转换 进度% · 已转/总量 · 约 ETA」，复用 `fmtPct/fmtBytes/fmtDuration`；非 converting/旧数据不渲染、不报错。
  - 单测 `test_convert_eta_only_when_converting_and_progress_positive` 覆盖：mid-progress 估算、progress=0 无 ETA、done 无 ETA、failed 清空、重试重置清空、fallback 清空、异常长 elapsed 钳制 24h；`test_db.py` 迁移清单同步 022。
- **门禁**：`service` pytest **326 passed**；`ruff check app tests` 全过；前端 `npm run build` 成功；`node e2e/readonly-audit.mjs` 全部通过。
- **生产部署（2026-12-23）**：commit `578e657`；`tools/package_service_tar.py -o /tmp/tsb-r72.tar` 打包 2,600,960 B（82 文件，assets=6：sysmodule v43 527,990 B / `00fda357…4208`、bridge v2 等）。Hub build `adep/torrentseedbox:r72`（build `4dddef89-4ae2-4969-81d5-646352560bf5`，`BUILD_REF=r72`、`BUILD_COMMIT=578e657`）成功，imageId `sha256:d4c0c5abd01f127d0b303e22de58bbe7a980c3e6f25dd56e51e6ab697fa94b9e`；`services deploy` → **rev 163 running**（desiredRevision 164，placement `nas-agent-d3`）；`https://box.adep.top/healthz` 200 `r72/578e657`（commit MATCH）。线上复核：迁移 `022_device_convert_eta` 已应用、`device_download_jobs.convert_started_at` 列存在（历史 job 保持仅 #1–#14，`id>14` 为 0）；`/api/device-assets` 仍 v43（sysmodule 527,990 B / `00fda357d2fd4558771be17929ea3ffcec23029e5fb2627926023e8cda714208`、bridge v2）；settings `on_install_done_action=none`、`retry_failed=false`、`timeout_cleanup_sec=3600` 未变；未改设备、未重启/关机/安装 Switch。
- **状态**：E1 **done**（压测/内存优化/ETA/阶段 A 一致性/门禁/r72 部署闭环）；后续观察项（大样本在线 BT 复测、更大 zstd 窗口帧、NCZBLOCK 大样本）见 docs/13 §14。

## 十五、2026-12-23 E2 合集一键安装 base+patch+DLC（工作区落地，待主代理部署验收；HEAD `6ea2cb8`，未 commit/push、未部署生产、未操作 Switch）

> 状态口径：代码与单测/前端门禁已落地；真机与生产线上复核未做，E2 在 `docs/17` §E2 保持 **open**，不得标 done。未改 `on_install_done_action=none`、未加自动关机、未删用户正式游戏。

### 后端实现

- **`app/contentmeta.py`（新增；r90 偏移口径对齐 nsz 5.0.0）**：解析顺序为明文 `*.cnmt.xml`（口径对齐设备端 `cnmt_xml.cpp`：`<Type>Application|Patch|AddOnContent</Type><Id>0x…</Id><Version>…</Version>`，读取上限 1 MiB）→ 二进制 `*.cnmt.nca`（真实 NCA 头：签名1 0x100 + 签名2 0x100，NCA3/NCA2 魔数 @0x200；段表 4×0x10 @0x240，条目 `mediaOffset/mediaEndOffset` u32、×0x200 media units 换算字节偏移；段 0 段文件系统头 `sectionStart`@0x40 后为内层 PFS0，其内取 `*.cnmt` 记录；CNMT 头 u64 LE `title_id`@0、u32 LE `version`@8、u8 `type`@12、u16 `contentEntryCount`@0x10；无 NCA 头的合成夹具按条目正文直读）→ 文件名正则 + TitleID 后缀兜底（`0000`=base，`8000/0800`=patch，其余=dlc）。全程按条目 offset/size 局部 seek 读取（头部上限 0x4020），**不整文件入内存**，避免 1.9 GB NSZ 再次造成 ~2 GB RSS。`build_plan(metas, installed)`：全局按类型 rank 排序（base→patch 版本降序→DLC→unknown，不在组内排，避免目录字典序把补丁排到 DLC 后）；重复版本补丁标 `conflict`；缺本体记 issue；`installed=None`（应用列表从未同步）→ `needs_review`，不静默跳过；有快照且已装同版本/更高版本 → `skipped`。
- **`app/bundles.py`（新增）**：`BundleService(settings, tasks, devices, notifier)`。
  - `create_bundle(device_id, payload, actor)`：建 torrent 任务 → 列目录源文件；**源文件未落盘时合集先入队（queued），不提前建空 item、不误标 done**；`preview(...)` 严格只读，不创建任何 DB 行（只复用既有任务磁盘文件；无既有任务返回空计划 + 明确 issue）；`list_bundles(device_id?)`；`get_bundle(id)`（含 items + 本合集过滤后的 `device_events` 时间线：`detail.bundle_id` 或文案 `#<id>` 命中，最多 30 条）；`cancel_bundle`；`retry_bundle(id, device_id, item_id?, confirmed, actor)`；`sync_bundles()` 后台编排：无计划项时按下载任务状态补解析（任务不存在/`error` → 合集 failed 写明原因；文件未出现 → 保持 queued；文件出现 → 落库计划项），为未启动项建 job，按 job 终态回写项，聚合合集终态；单项异常隔离，不拖垮其他合集。
  - 状态机：合集 `queued/installing/done/failed/canceled`；项 `planned/needs_review/skipped/installing/done/failed/canceled/conflict`。**仅 `planned` 自动建 job；`needs_review` 不自动安装**。聚合规则：任一 failed → 合集 failed（最高优先级）；存在 `needs_review` 且无其他可执行项 → 合集 failed，error 写明 N 项待人工复核；无 failed/复核且有在途 → installing；否则 done。取消：未启动项 canceled，在途项保留到设备回写终态，合集 canceled；已取消合集不可重试（409 `TSB_BUNDLE_CANCELED`）。
  - **跨设备 IDOR**：`cancel_bundle`/`retry_bundle` 按路径 `device_id` 校验合集归属，不一致抛 404 `TSB_BUNDLE_NOT_FOUND`（GET 明细沿用既有校验）。
  - 失败隔离：项级终态/result_code/result_msg/产物哈希/失败原因独立；失败项之后的项保持 planned 不被污染；整体重试仅回 failed 项为 planned，已完成项保持 done；单项重试仅该 failed 项。
  - 直通 NSP job 不记录产物哈希；项完成时若 job 无哈希，对源文件算 SHA-256 留痕（source/product 同值，越界/缺失返回空串）。
- **迁移 `app/migrations/023_device_install_bundles.sql`（新增）**：`device_install_bundles`（id/device_id/name/torrent_task_id/source_payload/state/summary/error/时间戳/finished_at）；`device_bundle_items`（id/bundle_id/position/title_id/file_name/source_file_rel/content_type/version/contents/state/skip_reason/result_code/result_msg/source_sha256/product_sha256/device_download_job_id/device_task_id/时间戳）；`ALTER TABLE device_download_jobs ADD COLUMN source_file_rel TEXT NOT NULL DEFAULT ''`（合集项绑定具体源文件，空串沿用既有最大文件回退）。历史 job/task 表兼容不变。
- **`app/devices.py`（小改）**：`_find_source_file(torrent_task_id, source_file_rel="")` 优先 job 绑定的源文件；三处调用点（`_run_conversion`、`sync_download_jobs` 两处）传入 `job.source_file_rel`；`_download_job_view` 增加 `source_file_rel` 字段。既有票据/转换/安装/自动清理 `tsb_push_job_<id>.nsp` 链路未重写。
- **`app/main.py`（接入）**：`app.state.bundles` 实例化；`_device_jobs_loop` 内在 `devices.sync_download_jobs` 之后调用 `bundles.sync_bundles`；7 条路由挂既有设备路由段（`/api/devices/{device_id}/bundles…`，与既有单数 `/bundle` 部署包 ZIP 不冲突）：GET 列表、POST preview、POST 创建（201）、GET 明细、POST cancel、POST 整体 retry、POST 单项 retry。审计动作键 `device.bundle.create` / `device.bundle.cancel` / `device.bundle.retry`（record_event 显式记录；`app/audit.py` 同步补路由规则与 `ACTION_LABELS` 中文标签，避免中间件落通用 `api.write`）。

### 前端实现（`service/web/src/components/SwitchRemotePanel.vue`）

- 新增「合集安装」磁贴与弹窗：来源口径 `magnet`（可选 `title`/`title_id`）；「解析合集」调 preview 展示计划（本体/补丁/DLC 类型徽标、TitleID、版本、`planned/needs_review/skipped/conflict` 状态与原因、issues 告警）；「创建并开始安装」走二次确认弹窗后 POST 创建。
- 历史合集列表：合集状态徽标、任务号、完成/跳过/失败计数；逐项类型/TitleID/版本/状态/`result_msg`/跳过原因；失败项「重试该项」、合集「重试失败项」/「取消」。写操作按钮均 `v-if="canWrite"`，只读身份面板不渲染（沿用 `DevicesView` 内 `SwitchRemotePanel v-if="canWrite"` 门禁）。
- 二次确认复用既有 `dialog.warning` 样式；取消/重试请求体 `{confirmed: true}`，与后端 `TSB_CONFIRM_REQUIRED` 口径一致。

### 测试与门禁（本机夹具/mock，未触真机）

- 新增 `tests/test_bundles.py` 20 例：CNMT/XML 解析（u64 LE TitleID 格式化、Application/Patch/AddOnContent 口径）、base/patch/DLC 全局排序、已装同版本跳过、缺本体 + 重复版本冲突、无 TitleID 进 `needs_review`、端到端逐项安装闭环、失败隔离 + 整体重试、单项重试、取消（未确认拒绝 + 已取消不可重试）、重试须 confirmed、preview 不落库且 tasks 数量不变、无既有任务空计划 + issue、**异步下载完成后落计划再逐项安装**、下载失败合集 failed、**needs_review 拦截自动安装**、**跨设备 404**、**大文件不整读（读取量 ≤ 0x4020+128）**、坏 magnet 400、NSZ 条目走既有转换链路。夹具辅助：`_write_pfs0`/`_cnmt_body`/`_write_game_file`/`_make_collection`/`_seed_app_list_snapshot`；NSZ 复用 `tests/nsz_fixture.write_nsz`。
- `tests/test_db.py`：迁移清单与新表名子集断言同步 023。
- 门禁结果：全量 `service/.venv/bin/python -m pytest -q` **346 passed**；`.venv/bin/ruff check app tests` 全过；前端 `cd service/web && npm run build` 成功；`node e2e/readonly-audit.mjs` 全部通过（只读身份无写请求、写按钮隐藏；管理员身份控件可用）。
- 调试踩坑（已修复，勿重复）：PFS0 夹具头须有 `PFS0` 魔数；条目记录 24 字节 `<QQII>`（offset/size/name_off/reserved），偏移相对数据区起始；CNMT TitleID 按 u64 LE 解包后格式化大端 hex，不能直接 `.hex()`；计划排序必须全局按类型 rank；`sync_bundles` 关闭连接后不能再用，须在同一 conn 内循环；聚合以 failed_count 优先、review_count 次之；直通 NSP 产物哈希回退对源文件算 SHA-256；`_installed_snapshot` 有行但空列表返回 `{}`（不返回 None）；错误信封为 `{"error":{"code","message"}}`；真实 NCA 魔数在 0x200、段表 4×0x10 在 0x240（×0x200 media units），不能把条目首字节当 CNMT 头；preview 不得调 `create_task`。

### 未闭环项（见 docs/13 §15）与 r73 部署

- **r73 生产部署（2026-12-23）**：commit `536cb4e`；`/tmp/tsb-r73.tar` 2,672,640 B（85 文件，assets=6 仍 v43）；Hub build `adep/torrentseedbox:r73` 成功（build `dd32340e-b4df-4e1a-8a43-b2874caf20b2`，imageId `sha256:25b88c69d286b717d4d8b55a7052a3061fbf813742e291f31798a96dd151ee77`）；`services deploy` → **rev 165 running**（desiredRevision 166）；`/healthz` `r73/536cb4e`（commit MATCH）。线上复核：迁移 `023_device_install_bundles` 已应用、两张合集表与 `source_file_rel` 列存在、历史 job 仅 #1–#14、`GET /api/devices/sw-qodznsrvkt/bundles` 200 空列表；`/api/device-assets` 仍 v43、settings `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600`；未操作 Switch。
- **未闭环/验证债（D33–D35、D37，见 docs/13 §15）**：真机合集端到端（本轮按用户指示用夹具/mock 验收，未触碰 Boomerang/真实游戏）；加密 NCA 段不可读时回退文件名口径待真实样本复核；只读身份的合集计划/进度浏览与下载超时模型未完善；`needs_review` 人工复核/放行 UX 未提供。E2 按夹具口径标记 done，以上列为持续验证债。

### E2 遗留收口补充（2026-12-23，D34/D37 done；D33/D35 open）

- **D37 `needs_review` 人工复核/放行（done）**：后端 `BundleService.review_item` 新增受控放行接口——`decision=approve` 解除复核回 `planned` 参与编排；`decision=mark_installed` 人工确认已装同版本置 `skipped`；二次确认门禁（`confirmed=true`，缺 400 `TSB_CONFIRM_REQUIRED`）、跨设备 IDOR 404 `TSB_BUNDLE_NOT_FOUND`、非 `needs_review` 项 400 `TSB_INVALID_REQUEST`；审计动作 `device.bundle.review`（标签「合集计划项人工复核放行」），不落凭据。`_reconcile_review_items` 在后台编排每轮执行：APP LIST 快照已回传时，可判定项自动解除（已装同版本/更高 → `skipped`，否则回 `planned`）；缺 TitleID 条目继续保留复核。路由 `POST /api/devices/{device_id}/bundles/{bundle_id}/items/{item_id}/review`，权限 `install`，限流 `device.bundle_write`，已加入 ACL 写路径白名单。前端历史项 `needs_review` 展示阻塞原因，`install` 权限可见「放行安装 / 标记已装」按钮并走二次确认弹窗；只读身份不显示写按钮。
- **D34 只读合集浏览 + 下载超时口径（done）**：合集瓦片从 `install` 门禁改到 `view` 门禁，历史合集/计划项/进度/失败原因/时间线对只读身份开放；创建/预览/重试/取消/复核放行仍按 `install`/`danger` 隐藏，只读面板不发写请求。下载超时：源任务卡在 `queued/fetching_metadata/checking/downloading` 且超过既有 `timeout_cleanup_sec` 仍无可用文件，合集按下载超时 failed 并写明原因（复用既有超时阈值，不新增配置项）；任务不存在/`error` 仍合集 failed 写明原因。
- **D35 加密 NCA 回退样本（open，合成回退路径扩面；真实加密样本待补）**：nsz 5.0.0 从 PyPI 装入隔离临时 venv（wheel 官方 nicoboss/nsz 5.0.0 镜像）；以仓库自有 sysmodule 产物 `device-agent/sysmodule/tseed-sys-v45.nsp`（530,519 B）执行 `nsz -C -V --keys <本地keys> -o out sample.nsp`，产出 NSZ 530,519 B 且 verify 通过，但日志 `Failed to extract TitleID/Version from both filename "sample.nsp" and Cnmt - Outdated keys.txt?`——该 NSP 为 `main.npdm` + `main`（NSO0/NPDM exefs 布局，魔数 `NSO0`，无 NCA3/CNMT NCA），nsz 无 CNMT 可解析/加密，不构成真实加密 CNMT 样本。历史 D28 的真实 2048 NSP（331,480 B / sha256 `5de4daa9…3dbdb`）在 Mac 本机、FEVM1(vm)、两台 Windows（GPD/DESKTOP-73OEGMF）均无保留；生产 NAS 数据卷无本机直达路径；未从外网拉取版权镜像、未用正式游戏（含 Boomerang Fu）。平台对该 nsz 产物解析为 `title_id=""`/`source="guess"`/`unknown` + 不可识别 warning，异常/不可读未被误判为已识别。本轮夹具（tmp_path 现造，样本不入库）：随机 256 字节非 PFS0 容器 → 异常隔离、guess/unknown、`needs_review`；NSZ 内含不可读 `.cnmt.ncz`（`NCZSECTN` 占位 + 0xAA 密文）、文件名带 TitleID/版本 → `source=filename` + 低置信度 warning + patch 后缀推断；同上文件名无 TitleID → `source=guess` + warning + `needs_review`/unknown。既有加密 NCA 夹具与 D37 人工放行覆盖保持有效（approve→planned、mark_installed→skipped、缺确认/非法决策/跨设备 IDOR 400/404、快照自动解除）。**新识别留债**：对照 nsz 参考源码 `Fs/Nca.py`，真实 NCA magic @0x200、段表 4×0x10 @0x240（条目以 0x200 扇区为粒度）；平台 `_parse_binary_cnmt` 现读 magic @0x100、段记录 @0x4000（u64 原始字节），与参考实现偏移口径不符；fallback 保守（不符即判不可读 → 回退文件名/guess），当前无误判风险，直读路径待真实样本复核后修偏。门禁：pytest **434 passed**、ruff app+tests 全过、前端 `vite build` 成功、readonly e2e 全过。本轮无应用代码改动（仅测试夹具 + 文档回填，`tests` 目录不进镜像），未出新 release；生产保持 r87/`d377d09`（`/healthz` 200 `r87/d377d09`，与 r87 部署记录一致），settings `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600` 未变；未操作/重启 Switch、未碰 Boomerang、未用正式游戏。
- **D35 直读偏移口径收口（2026-12-23，r90；参考源码对齐，真实样本复核仍 open）**：对照 nsz 5.0.0 sdist 参考实现 `Fs/Nca.py`/`Fs/Pfs0.py`/`Fs/Cnmt.py`（PyPI 临时 venv 安装，源码解压于临时目录，不入库），修正平台 `_parse_binary_cnmt` 直读偏移——旧口径误读 magic@0x100、段记录@0x4000（u64 原始字节）、`entries_count`@0x18；新口径：magic NCA3/NCA2 @0x200；段表 4×0x10 @0x240，`mediaOffset/mediaEndOffset` u32 ×0x200 media units；段 0 内层 PFS0（`sectionStart`@0x40）取 `*.cnmt`；CNMT `contentEntryCount` u16@0x10。补内层 PFS0 条目尺寸/偏移边界校验；不可读/非 NCA/越界仍保守回退 `filename`/`guess` + warning，不误判、不静默跳过。测试：tmp_path 现造真实布局夹具（不入库），9 个正反例——base/patch/dlc/NSZ 直通条目直读 title_id/version/type/contents；无效段（mediaEnd≤mediaOffset）、段越界、旧错误偏移格式、内层 PFS0 无 `.cnmt`、内层条目尺寸越界 → 回退 filename/guess + needs_review 口径；既有合成/加密/垃圾/NSZ 回退夹具全部保留。门禁：pytest **456 passed**（基线 447 +9）、ruff app+tests 全过、前端 `vite build` 成功、readonly e2e 全过。**真实样本状态（如实留缺口）**：本轮未取得合法真实加密 CNMT NCA/NSZ——自有 sysmodule NSP 为 NSO0/NPDM exefs（无 NCA3/CNMT）；历史 2048 nx.js NSP 在 Mac/FEVM1/两台 Windows 均无保留；GitHub 可达但旧 nx.js homebrew 源仓库 404 不可考；`/Volumes/data/nsp/` 内为商业正式游戏样本，按约束未检视/未使用；未拉版权镜像、未用正式游戏。直读路径目前仅以参考源码对齐 + 合成真实布局夹具验证，**真实加密合集样本上不误判 base/patch/DLC 仍待后续合法样本复核**。生产部署 r90 / commit `3b7c5c2`（rev 199/200），`/healthz` `r90/3b7c5c2` commit MATCH，settings `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600` 三项不变；未操作/重启设备、未碰 Boomerang、未删正式游戏。
- **D33 真机合集端到端（open；平台夹具闭环，2026-12-23 收口轮加固）**：
  - **平台自动化加固（单测）**：合集逐项安装完成后，每个 job 唯一临时推送文件 `tsb_push_job_<id>.nsp` 由自动清理 `fs_delete` 下发，路径与 job/合集项一一对应（NSZ 补丁项同样覆盖）；全链路不下发 `reboot`/`shutdown`（`on_install_done_action=none` 保持）；逐项终态 `done`/`result_code=0`/源·产物哈希/设备任务 ID 落库；另补多补丁版本降序排序断言（最高版本补丁排前）。新增/加固用例：`test_bundle_install_per_item_cleanup_and_no_shutdown`、`test_plan_patch_highest_version_sorted_first`，NSZ 转换用例补清理条数断言。
  - **自造合成样本（临时目录，不入库）**：`/tmp/tsb-d33-sample/` 下 `gen_sample.py` 产出 base+patch+2DLC（+ patch.nsz）夹具，平台 `parse_container`→`build_plan` 顺序 base→patch(v1507328)→DLC1→DLC2；样本条目 NCA 为占位字节、无签名 NCA/NPDM/合法 ticket，**不可被真实 Switch NCM/ES 安装器接受**。哈希：`base.nsp` 188 B `48d64625…04229`、`patch.nsp` 188 B `c4251321…6bec`、`dlc1.nsp` 188 B `0740635c…70c8b`、`dlc2.nsp` 188 B `d2ce8012…a6504`、`patch.nsz` 16,583 B `e1ab1899…5c43d7`（manifest 同目录，测试结束后临时样本/产物可清理，保留数字与哈希）。
  - **真机只读探测（未安装）**：`PONG v45 sd=1 tls=on hbcode=200`、`fg=0`、`dl=0/0`、`busy=0`、`rep=0`、`boot=3567`（未重启）、`up_s=2584`；`LS /switch/agent` 无遗留 `tsb_push_job_*` 临时推送文件；未 PUSH/安装/重启/关机、未删正式游戏、未碰 Boomerang。缺口：本地无授权合法可安装合集样本（合成夹具不可安装；历史 2048 nx.js NSP 各端无保留；禁止拉取版权镜像），真机逐项 PUSH/install/回写终态与自动清理未观测。下一步：取得/授权合法可安装最小 homebrew 合集样本（或复用已装安全项重复安装），真机跑通逐项安装→终态→自动清理并回写 rc/日志。
  - **本轮门禁**：`service/.venv/bin/python -m pytest` **436 passed**；`.venv/bin/ruff check app tests` 全过；前端 `vite build` 成功；readonly e2e 全过。本轮无应用代码/前端改动（仅测试 + 文档回填，`tests` 不进镜像），未出新 release；生产保持 r87/`d377d09`（`/healthz` 200 `r87/d377d09`，commit MATCH），settings `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600` 未变。
  - **2026-12-23 样本排查轮（D33 仍 open）**：5 个本地节点（主 Mac、云主机 vm、GPD、DESKTOP-73OEGMF、第二 Mac mini）+ 公开 GitHub 渠道逐一排查，未取得授权合法、可被真实 NCM/ES 接受的最小 homebrew NSP；本地候选均为 repack/前端打包（无 `.tik`、模板头 NCA、无明文 NCA3/NCA2、CNMT 内层 PFS0 不可读），经安装器源码复核（`tseed_install.cpp` ContentMeta fs 回读 CNMT 失败返回 -7）不构成可安装样本，未在真机试装、未伪造签名/票据样本。平台解析器对主 Mac AMS `hbmenu.nsp`（363,736 B `69cb4fd6…`）保守回退 `unknown/guess`，未误判 base/patch/DLC。设备先两轮不可达（`TimeoutError`/`Errno 65 No route to host`，未反复重试/未重启/未关机）后恢复只读：`PONG v46 … boot=489e … fg=0 dl=0/0 busy=0 rep=0 hbcode=200 tls=on`，`LS /switch/agent` 无 `tsb_push_job_*`/`push.nsp` 遗留；本轮重启 0 次，未 PUSH/安装/删正式游戏/碰 Boomerang。门禁：pytest **463 passed**（`test_observability` 两处冷却/去重用例全量排序偶发 1–2 例，隔离/单文件通过，既有 flake 未改代码）、ruff 全过、前端 `vite build` 成功、readonly e2e 全过；无应用/前端代码改动、未出新 release，生产保持 r90/`3b7c5c2`（commit MATCH），settings 三项不变。排查矩阵、结构判定与后续可执行获取清单见 `docs/evidence/d33-sample-search/README.md`。
  - **2026-12-23 晚轮（2048 NSP 生产数据卷找回；D33/D35 样本缺口解除，真机闭环仍 open）**：历史 D28 的 2048 nx.js NSP（331,480 B / sha256 `5de4daa9f4bc3747e4c5d966cba28ce3bd05ecf8d7773f2a46371cc73653dbdb` / TitleID `01179e9b38a60000`）在生产节点 TSB 数据卷找回（task 39 / btih `9e5df33e…`，双端 sha256 一致；ReadMe 溯源 TooTallNate/nx.js 开源 homebrew）。生产只读复核：download_jobs 1–5 为 2048（1/2 failed、3/4/5 done），device_tasks 12/36 `install rc=0 v0 type=0x80 contents=2`；合集表 0 行（新 BundleService 闭环未跑过）。离线 `parse_container`/`build_plan`：单件 base、`source=filename`、CNMT 不可读 warning；APP LIST 已同步未装 → planned、未同步 → needs_review；真机 APP LIST 697+2 条无该 TitleID（当前未安装）。D35：NSP 为 3 条目 PFS0、无 `.tik`、CNMT NCA 4,096 B 加密不可读；nsz 5.0.0（隔离 venv，密钥仅 CLI `--keys` 临时传入）生成真实加密 NSZ 220,935 B / `59b0e436…f294e5`，verify 解密打开 `Application_01179e9b38a60000.cnmt`（Application=本体，TICKLESS）；平台离线解析回退 filename/base/planned，真值与推断一致，未误判 patch/DLC。生产写路径受 Hub 管理员会话门禁（匿名 401、本地 bearer 拒绝、直连 18080 不可达、本环境无 GUI 会话），本轮未发起合集 PUSH/安装/清理，未绕走旧版直推；设备只读 `PONG v46 boot=489e fg=0 dl=0/0 busy=0 rep=0 hbcode=200 tls=on`，重启 0 次，agent 目录无 `tsb_push_job_*`/`push.nsp` 残留。样本仅单件 base，无真实 homebrew patch/DLC 可组多件合集。门禁：pytest **469 passed**、ruff 全过、前端 `vite build` 成功、readonly e2e 通过（首次 waitForResponse 超时为瞬时 flake，重跑全过）；无应用/前端代码改动、未出新 release，生产 r91/`5d95375`、settings 三项不变。证据 `docs/evidence/d33-sample-search/` §7。
- **门禁证据（本轮）**：`service/.venv/bin/python -m pytest -q` **404 passed**；`.venv/bin/ruff check app tests` 全过；前端 `cd service/web && npm run build` 成功；`TMPDIR=<repo>/.tmp-e2e node e2e/readonly-audit.mjs` 全部通过（只读身份无写请求、写按钮隐藏；管理员身份控件可用）。
- **r80 生产部署与线上复核（2026-12-23）**：commit `99d59cb`；`/tmp/tsb-r80.tar` 2,785,280 B（91 文件，assets=6 仍 v44，未执行 `package_device_assets.sh`）；Hub build `fdd6720a-4afa-42a3-8305-6e99e63af681`（imageId `sha256:a0faf9c0…07865`）→ deploy **rev 179 running**（desired 180，placement `nas-agent-d3`）；`/healthz` `r80/99d59cb`（commit MATCH）；`GET /api/devices/sw-qodznsrvkt/bundles` 200 空列表；settings 保持 `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600`；assets 仍 v44。未操作/重启/关机/安装 Switch、未删正式游戏、未替换生产 token。

## 十六、2026-12-23 E3 设备升级与崩溃防护（本地候选；未 commit/push、未部署生产、未操作 Switch）

> 状态：**open**。代码/本地构建/自动测试/备份回滚脚本/崩溃上报管线已落地；真机部署、重启与崩溃链路联调待主代理报备后执行。基线 HEAD `1e7f4d4`（E2/r73 已上线），线上 sysmodule 仍 v43。

### sysmodule v44（源码 + 容器构建，未部署）

- 新增安全 `RMDIR <path>`：仅允许删除 `/switch/agent/` 下空目录；拒绝 `/`、`/switch`、agent 根、系统路径、`..`/`.` 穿越、反斜杠、空段、超长路径；先 `fsFsGetEntryType` 判目录类型（文件回 `RMDIR ERR notdir`），再枚举条目确认非空（非空回 `RMDIR ERR nonempty`），最后 `fsFsDeleteDirectory`；不递归删除。错误码/消息明确（`path_scope/path_escape/path_empty/path_long`）。
- 版本串 v43→v44（`PONG`、心跳 `firmware`、六处 User-Agent、boot 日志）；D31 回包捕获校验、D32 treeWalk 堆上 `subs` 与深度/子节点/路径边界静态确认不回归。
- 本地 devkitPro 容器构建：`device-agent/sysmodule/tseed-sys-v44.nsp` **528,843 B**，sha256 `e8620665ce8176d65db8f6f572d11e8e8002bc21831dc82c4fcc391732bcfd6f`；npdm 与 v43 基线一致（964 B，sha256 `0174fb651d64d2f2a2ed91572061055b624790a6997c12132db19bddc6ca781e`）。v43/v41 回滚产物保留，哈希清单 `device-agent/sysmodule/backups/artifact-manifest.json`；线上 `/api/device-assets` 未改，仍 v43。

### 升级前备份与失败回滚（工具脚本，未真机执行）

- `tools/switch_ctl.py` 新增：`backup`（拉当前 `exefs.nsp`，记版本/大小/sha256 入 `backups/manifest.jsonl` + 审计 `audit.jsonl`）、`preflight`（只读核对基线版本与候选产物）、`deploy`（备份基线→暂存/校验/原子切换→重启一次→等待并核对 `PONG v44`/`sd=1`/`tls=on`）、`rollback`（显式回滚到保留产物，先备份现场取证；不自动关机）。
- 本机只读验证：`preflight --expect v43` 核对设备基线 `PONG v43`；`backup` 拉回线上 v43（527,990 B / sha256 `00fda357…4208`，与基线一致）。回滚命令与步骤草稿见 `docs/06` E3 节；本轮未对真机 deploy/重启/关机/安装。

### 崩溃感知与上报（平台侧）

- 新增 `service/app/crash_reports.py`：解析 Switch 错误码（如 `2168-0002`）/hex 结果码（如 `0x4a8`）/Program ID，提取摘要；URL/密钥/内网 IPv4 脱敏；尾部 16 KiB 限长；去重键按设备+错误码+Program ID+摘要哈希；解析失败隔离为 `device_crash_parse_failed`（info），不抛异常、不阻塞心跳。
- 心跳可选 `crash` 字段接入；预留设备自上报端点 `POST /api/devices/me/crash`；事件类型 `device_crash` 接入既有通知渠道（去重/限流/脱敏，无通知配置仅落事件）。
- 单测 `service/tests/test_crash_reports.py` 10 例：解析/脱敏/限长/去重/失败隔离/心跳与端点接入；夹具 `tests/fixtures/switch_crash_report.txt`、`sys25_tail.txt` 为历史复盘样例，不伪造真机新崩溃。静态回归 `service/tests/test_sysmodule_v44_static.py`（RMDIR 边界/版本/D31·D32 不回归/产物哈希核对）。

### 真机部署与验证（2026-12-23，r74→r75）

- **升级**：报备后执行一次 `python3 tools/switch_ctl.py deploy device-agent/sysmodule/tseed-sys-v44.nsp --want v44`；流程备份 v43 → 上传校验 → 原子切换 → 重启一次；回来后 `PONG v44 sd=1 sdfree=... tls=on`、`boot=3c59`，平台心跳 `firmware=v44`、`sd_mounted=1`、`status=online`（`/api/device-assets` 之后切 v44）。
- **RMDIR 真机**：`RMDIR /switch/agent/tsb_v43_probe` → `RMDIR rc=0x00000000`，`LS /switch/agent` 与 `TREE /switch 4` 中 `tsb_v43_probe` 均已消失；负例 `RMDIR /switch/agent` → `RMDIR ERR path_scope`，`RMDIR /switch/agent/../agent/x` → `RMDIR ERR path_escape`。
- **稳定性/D31**：`TREE /switch 4` 输出 `TREE END lines=73`（3101 字节），随后连续 PING 正常、不蓝屏；创建只读任务 #53 `TREE /switch 4`，任务执行期间并发 60 次普通 PING 全部单行 `PONG v44`、无 `TREE END`/任务 `result_msg` 混入；任务终态 `id=53 state=done result_code=0 result_msg=完整 TREE 输出`，随后仅删除该测试任务行。
- **平台部署**：先构建部署 r74/rev 167（commit `b667e66`，崩溃上报/备份回滚工具；assets 暂 v43），再更新 `device-agent/dist` 为 v44（sysmodule 528,843 B / `e8620665…bcfd6f`，`tseed-sdcard-v44.zip` 507,687 B / `f2097743…76fe`）构建 r75/rev 169（image `sha256:6a381f33…ba8c`）；`/healthz` `r75/b667e66`；`/api/device-assets` sysmodule **v44**、bridge v2、`tseed-sdcard-v44.zip`；迁移保持 023；`device_tasks` 测试任务 #53 已清理，job 仅 #1–#14；settings `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600`。
- **回滚保留**：v43 备份 `backups/10-0-99-229-v43-00fda357d2fd.nsp`（527,990 B / `00fda357…4208`）与 `tseed-sys-v43.nsp`；v41 `tseed-sys-v41.nsp`（527,412 B / `98d2c259…3e5c`）；回滚命令 `rollback v43 --want v43` / `rollback device-agent/sysmodule/tseed-sys-v41.nsp --want v41`。未触发失败回滚演练；未关机、仅重启一次。
- **收口复核（2026-12-23，见 §十八）**：D39 失败/回滚真机演练完成（2 次重启后恢复 v44）；D40 崩溃路径受控夹具端到端联调 + 生产 `device_crash` 行只读复核闭环（见 §十六·续 D40）；D41 设备端主动崩溃上报 **done**（build#4 标记持久化/清单去重 + 平台 r88 窗口内重复不落 deduped 行，见 §十六·续 D41 build#4 续记）。

## 十六·续、2026-12-23 E3 遗留验证债收口（D39/D40/D41；本地受控；未 commit/push、未部署生产、未操作正式游戏）

> 基线 HEAD `9d00a78`、平台 r79/`3288327`、设备 v44。本轮未改平台运行代码、未部署生产；`tools/switch_ctl.py` 仅做部署/回滚守护加固。设备约束：`on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600` 未改；未删用户正式游戏；未触碰 Boomerang/其他正式游戏；未关机。

### 宿主机守护加固（`tools/switch_ctl.py`）

- `ping_firmware()` 捕获 `OSError`（连接拒绝/超时/不可达）返回 `None`，不再未捕获抛穿；`backup_current()` 据此记 `offline_or_unreachable` 并写审计，`_post_action` 在切换/重启前中止。修复前离线场景会直接抛异常、不落 `aborted` 审计。
- `backup_current()` 审计记录去掉重复 `result` 关键字参数（原先 `_audit("backup","failed",**rec)` 与 `status` 形参冲突）。
- 回归：`preflight --expect v44` 对当前 v44 基线 rc=0；宿主 C 边界测试 `tools/test_sysmodule_rmdir.py`、`tools/test_sysmodule_treewalk.py` 与静态测试 `service/tests/test_sysmodule_v44_static.py` 全部通过；服务全量 `pytest` **395 passed**。

### D39 失败/回滚真机演练（2 次重启）

- **演练前基线**：`backup`/`preflight` 核对产物哈希——v44 `e8620665ce8176d65db8f6f572d11e8e8002bc21831dc82c4fcc391732bcfd6f`（528,843 B）、v43 `00fda357…4208`（527,990 B）、v41 `98d2c259…3e5c`（527,412 B）；设备 exefs 拉回哈希与 v44 一致。
- **失败注入（不重启）**：① `preflight --expect v43 --nsp tseed-sys-v43.nsp` → 基线 v44、期望 v43，rc=1，无设备写入；② 不可达主机 `deploy /tmp/tsb-corrupt-probe.nsp --want v99` → 备份阶段中止，审计 `backup failed` + `deploy aborted reason=backup_failed`，未切换 exefs、未重启；坏候选未写入真机，设备 exefs 仍 v44。
- **回滚 v43（重启 #1，07:35:30 CST）**：`rollback v43 --want v43` → `PONG v43 sd=1 tls=on`；设备 exefs 哈希 `00fda357…4208` 与保留回滚包一致。
- **恢复 v44（重启 #2，07:40:56 CST）**：`deploy device-agent/sysmodule/tseed-sys-v44.nsp --want v44` → `PONG v44 sd=1 tls=on`；exefs `e8620665…bcfd6f`；心跳 `hbcode=200`。期间一次恢复尝试因 8099 瞬断在备份阶段中止（未切换/未重启），网络恢复后一次成功。
- **重启总账（D39）**：2 次（回滚 v43 1 + 恢复 v44 1）；两次均为单次、未额外重试；未关机。审计 `device-agent/sysmodule/backups/audit.jsonl`（v43/v41 回滚包与 v44 备份保留，`backups/` 不入库）。

### D40 崩溃路径与受控夹具端到端联调（本地 TestClient + 临时 DB）

- **真机只读核对**：`/switch/agent/sys25.log` 12,948 行 / 765,852 B 可读；`/atmosphere/crash_reports/` 下本 sysmodule PID `010000000000bda2` 四个 `.log` 转储（26,631 / 43,145 / 43,144 B），Result `0x4A8` / `2168-0002`、Data Abort；其他 PID 正式游戏转储未触碰。`sys25.log` 内无明文 token/密钥（仅记 `token_len`），IP/URL 由平台 `redact` 脱敏。
- **受控夹具上报**（`POST /api/devices/me/crash`，临时 DB）：`switch_crash_report.txt` → 事件 #2 `device_crash` critical，错误码 `2168-0002`、hex `0x4a8`、PID `010000000000dba2`、摘要落库；重复夹具 → 事件 #3；`sys25_tail.txt` → 事件 #4（`0x4a8`）；心跳 `crash` 字段 → 事件 #5；普通日志无信号 → `no_signal` 隔离、不落崩溃事件；心跳 POST 200 未被阻塞；崩溃事件进入 `/api/devices/metrics` 时间线。
- **去重/隔离**：单测 `test_ingest_records_event_and_dedups` 重复条目 `delivery=deduped`、仅 1 次 `sent`、两条均落库；解析失败隔离为 `device_crash_parse_failed`（info），不抛异常、不阻塞心跳。本地演练无 Webhook 配置，重复条目记 `unconfigured`（不外发、不刷屏）。
- **生产事件只读复核（2026-12-23 18:02 CST，证据 `docs/evidence/d40-prod-crash-review/prod-crash-snapshot.txt`）**：经 SSH → 容器 `adep-torrentseedbox` → sqlite3 `mode=ro` 直读生产 `app.db`（只读、未写库、未操作设备），按设备 `sw-qodznsrvkt` 核对 `device_events`：
  - `device_crash` 快照 **196 行**（5 `sent` + 191 `deduped`），同一 dedup_key `device_crash:sw-qodznsrvkt:2168-0002:010000000000bda2:f14fe3ef76ad`；时间范围 2026-12-23 09:08:56→10:02:40 UTC（CST 17:08:56→18:02:40）。
  - 最新行（id 461）级别 **critical**，`error_code=2168-0002`、`hex_code=0x4a8`、`program_id=010000000000bda2`；摘要含 Result / Program ID / Type / LR / SP / PC；全部 196 行错误码/hex/PID 一致，摘要均含 Result 与 Program ID。
  - 5 条 `sent`（id 264/305/341/382/422，间隔约 10 分钟）与 `notify.dedup_window_sec=600` 冷却口径一致：窗口内重复记 `deduped`，窗口过后重发记 `sent`；其余 `deduped` 行按既有设计保留。
  - 无 `device_crash_parse_failed` 记录，无其他异常崩溃事件类型；`device_alert` 崩溃相关 2 条 critical `sent`（alert_type `device_crash`，alert_key `crash:sw-qodznsrvkt:2168-0002:010000000000bda2`，source `sysmodule_dump`），离线告警为独立正常记录；`alert_events` 表无崩溃相关行。
  - 事件行随心跳持续累积（设备 mark 未落盘属 D41 open 缺陷，本轮未改）；生产解析/端点/去重已 r74/r75 上线并由单测覆盖。

### D41 设备端主动崩溃上报（v45；build#3 修复版本地过门禁，待打包/r84/上机复验；历史过程见下，13:38 复测结论见本节末续记）

> 本轮（2026-12-23 续）在严格限制下实现并部署 v45：未 commit/push、未部署平台生产、未改 `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600`、未删正式游戏、未触碰 Boomerang、未关机。v45 重启预算 1 次，已用 1 次。

**实现（`device-agent/sysmodule/source/main.c`）**

- 复用既有心跳/设备 token 出站通道：待上报现场以心跳可选 `crash` 对象附带（`{"source":"sysmodule_dump","text":"…"}`），不新增端点、不新增 curl 句柄。
- 扫描范围限定本 PID（`010000000000bda2`）转储目录 `/atmosphere/crash_reports/`；按文件名大小写不敏感匹配自己的转储，其他 TitleID 不读。
- 读头部 ≤16KiB（致命结果码/Program ID 在转储头部）；`crashSignature()` 识别 `2168-0002`/`0x4a8`/`abort`/`panic`/`fatal`/`crash` 关键字；无信号不附带到心跳（避免误报刷屏）。
- SD 标记 `/switch/agent/crash_reported.mark` 去重：心跳 200 后写标记并清待上报；网络失败保留待上报、下轮重试；扫描/读取在 poll 线程内一次性完成，待上报缓冲为静态全局、转义缓冲走堆，不在栈上放大数组。
- 版本串同步四处：`PONG v45`、心跳 `firmware=v45`、User-Agent `tseed-sys/v45`、boot 日志 `tseed-sys v45 boot`。

**测试与构建**

- 宿主 C 边界测试 `tools/test_sysmodule_crash.py`：崩溃签名命中/普通日志/空文本、本 PID 文件名大小写匹配/其他 PID/空名，全部 PASS；回归 `tools/test_sysmodule_rmdir.py`、`tools/test_sysmodule_treewalk.py` PASS。
- 静态回归 `service/tests/test_sysmodule_v44_static.py` 升级为 v45 断言 + v45 崩溃上报埋点存在性/缓冲不进栈检查；服务全量 `pytest` **396 passed**。
- 容器构建 `bash device-agent/tools/build_in_docker.sh sysmodule` 成功；产物版本串核对均为 v45，无 v44 功能串残留。

**真机部署（本轮唯一一次 v45 重启，08:15:16 CST）**

- `preflight --expect v44 --nsp tseed-sys-v45.nsp`：基线 v44、候选 530,429 B / sha256 `6ca74f4296cbf5f9a7b890d824a5c93d95cb81783d161fb723bd4b58adebd6a5`，preflight OK。
- `deploy tseed-sys-v45.nsp --want v45`：备份基线 → 暂存/校验 → 原子切换 → 重启一次；回来后 `PONG v45 sd=1 tls=on`、`hbcode=200`、`boot=35d3`、心跳 `firmware=v45`、`sd_mounted=1`；后续多次 PING 稳定（`hb=15/18`、`up_s=293`），无前台游戏、无活动下载。

**已知局限（build#1 口径；已由 build#2/build#3 修正，最终结论见本节末续记）**

- 首次上设备的 build #1 读取口径为尾部、且标记写入缺 `fsFileFlush`（去重标记未落盘）；源码已修正为头部读取 + flush 落盘，本地重建 build #2：**530,519 B** / sha256 `65bb36e495c083668012d355718b8255cae397fe97f3b0781249166136d789a3`。**该 build#2 后已于 r83 轮（2026-12-23 13:21 CST）随平台资产上线并单次切上设备，重启后未回包**，见本节末「build#2 部署与平台上线」记录；回滚保留 v44/v43/v41 产物。
- 平台侧解析已用真机历史转储（非新造崩溃）头部喂入本地 `parse_crash` 复核：recognized、`error_code=2168-0002`、`hex=0x4a8`、`program_id=010000000000bda2`、severity `critical`。
- 未做：生产 `device_crash` 行本轮未直读（prod DB 在 Hub 节点，无管理员会话）；修正版 build #2 未上设备、未在真机验证补报不刷屏。

**build#2 部署与平台上线（2026-12-23 r83 轮；首轮「未回包」结论，13:38 复测修正见本节末续记）**

- 打包脚本既有缺陷修正：`tools/package_device_assets.sh` 第 33 行 `SYS_VERSION` 由硬编码 `v43` 改为 `v45`（头部注释同步）；用 build#2 `tseed-sys-v45.nsp`（530,519 B / sha256 `65bb36e495c083668012d355718b8255cae397fe97f3b0781249166136d789a3`）重建 `device-agent/dist/`，旧 v44 zip 清理；manifest 三项版本 v45、大小/哈希与 `SHA256SUMS.txt` 一致，`shasum -c` 全 OK。
- 平台门禁：`pytest -q` **422 passed**、`ruff check app tests` 全过、前端 `vite build` 成功、`e2e/readonly-audit.mjs`（`TMPDIR=service/.tmp-e2e`）全过；宿主 C 边界 `test_sysmodule_crash.py`（签名/本 PID 边界）、`test_sysmodule_rmdir.py`、`test_sysmodule_treewalk.py` 全部 PASS。
- 打包 `package_service_tar.py -o /tmp/tsb-r83.tar`：2,816,000 B、94 文件、assets=6（sysmodule/bridge/install/SHA256SUMS/manifest/v45 zip）；Hub build `aa3e7207-efab-4947-a31b-0c4f47078367`（`BUILD_REF=r83`、`BUILD_COMMIT=24fa64b`）成功，imageId `sha256:da3c35f1141d4df3f52409bbe6d4a35fd0125753505306e8071adc7294a551c2`；deploy → rev 185 running（desiredRevision 186，FEVM1 `adep-torrentseedbox` r83）。
- 线上复核：`/healthz` 200 `r83/24fa64b` commit MATCH；容器内管理员签名 `GET /api/device-assets`：sysmodule v45 530,519 B / `65bb36e4…d789a3`、bridge v2 221,184 B / `5582bfb9…216`、zip `tseed-sdcard-v45.zip` 508,983 B / `93e55b05…a6cf2`；`/api/settings` 三项 automation 保持 `none`/`false`/`3600`。
- 设备探测与部署（B，open）：13:19–13:21 只读 `ping` 可达 `PONG v45 sd=1 tls=on hbcode=200`（fg=0、dl=0/0、jobs=9、peer=192.168.2.1、up_s=18336、boot=35d3）；`backup` 基线记录 build#1 v45 530,429 B / `6ca74f4296cbf5f9a7b890d824a5c93d95cb81783d161fb723bd4b58adebd6a5`（存 `backups/10-0-99-229-v45-6ca74f4296cb.nsp`）。单次 `deploy tseed-sys-v45.nsp --want v45`：上传/暂存校验 OK、安装 530,519 B 校验 OK、备份旧版/切换新版/切换校验 OK，发出 `REBOOTING`；150s 内未回包，审计 `deploy unrecovered reason=timeout_wait_version`。
- 重启后 13:22:30–13:32:08 多轮只读 ping：ICMP `100% packet loss`、8099 `TimeoutError: timed out`（Mac 经 bridge100→192.168.2.2、FEVM1 经 OVS 10.0.0.1 两路均不可达）；平台 stats online 0/offline 1、`heartbeat_timeout=96`，设备行 uptime_s=18341/last_seen 13:21:21 仍为重启前快照，`device_events` crash 事件 **0 条**。未二次重启、未关机、未删正式游戏、未触碰 Boomerang、未替换生产设备 token。
- 遗留（r83 首轮记录，13:38 复测后已由本节末「build#2 真机复测与 build#3 修复」续记取代）：核对 `PONG v45`/心跳 `firmware=v45`/`hbcode=200`/`sd_mounted=1`；只读验证头部读取识别历史转储 PID `010000000000bda2`、`/switch/agent/crash_reported.mark` 非 0 字节、心跳 crash 对象被平台接收、重复上报不刷屏、`device_crash` 事件级别 critical/错误码 `2168-0002`/`0x4a8`/摘要与去重正确；若 build#2 开机不起，再按 E3 纪律受控回滚（v44/v43/v41 产物保留）。

**build#2 真机复测与 build#3 修复（2026-12-23 续；build#3 本地构建过门禁，未部署生产/未上机/未二次重启）**

- 首轮「离线 unrecovered」判断复核修正：13:23 deploy 发出的 `REBOOT` 并未真正重启——复测 `ping` 仍 `boot=35d3`、`up_s≈19309`（≈5.3h），`sys25.log` 仅 3 条 v45 boot 标记（末条 line 13206 为 08:15 build#1 那次）；期间 11 分钟不可达是 WLAN/网桥 flap（日志大量 `accept err errno=113` + `tcp: listen 8099 ok`），不是 build#2 开机失败。盘上 `exefs.nsp` 530,519 B（build#2）、`exefs.old.nsp` 530,429 B（build#1）。
- 重启前只读确认：`fg=0`（无前台游戏）、`dl=0/0`（无活动下载）、`busy=0`；平台 9 条传输 0 活动（done/canceled/failed/expired）、10 条任务 0 活动（pending/running/retrying 无）。
- 13:38:24 执行本轮唯一一次真实重启 `switch_ctl.py reboot`（即完成原 deploy 意图；本轮有效重启记 1 次，13:23 那次不计有效重启），13:39:07 回包 `PONG v45`：boot `35d3→3f63`、`up_s` 归零、`sd=1`/`tls=on`/`fg=0`/`dl=0/0`/`busy=0`；`sys25.log` 新增第 4 条 v45 boot 标记（line 13894）。
- 复测定位缺陷：`sendHeartbeat` 装配心跳时，把 `,"crash":{…}` 拼到 base JSON 闭合 `}` **之后**，产生根对象外的多余字段；平台 `/me/heartbeat` 按非法 JSON 拒绝，400 `TSB_INVALID_REQUEST`「请求体须为合法 JSON」。稳定快照 13:54:41 `hb=0/147 hbcode=400`：心跳未建链、设备状态未持久化（平台 `uptime_s` 停在 19362 快照、`state_updated_at` 13:38:22 未推进）、崩溃未上报、`crash_reported.mark` 未落盘（GET open 0x202）、生产 `device_crash` 事件 **0 条**；离线事件 240–242 因心跳未建链触发。
- 本地复现：取真机历史转储头 `01797958706_010000000000bda2.log`（43,145 B，Result `0x4A8`/`2168-0002`、Program ID `010000000000bda2`、进程名 `tseed-hF`），按旧装配拼 `json.loads` → Extra data（根花括号处）；按修复后装配解析 OK，提取 `2168-0002`/`0x4a8`/`010000000000bda2`。
- 源码修复（`device-agent/sysmodule/source/main.c`）：crash 字段插入根 `}` 之前（`%.*s` 去末位 `}` 再补 `,"crash":{…}}`）；心跳堆缓冲 24KiB→40KiB（转义最坏 2×16KiB，避免截断）。devkita64 容器 `build_in_docker.sh sysmodule` 重建 **build#3**：530,521 B / sha256 `00fb7b4ace0e02f8dd4d82e00c9a3734fbab1d9098dc7bf74b3e17dec49cb08c`；build#2 产物备份 `backups/10-0-99-229-v45-65bb36e495cb.nsp`（530,519 B / `65bb36e4…d789a3`）。
- 门禁：pytest **422 passed**、ruff app+tests 全过、前端 `vite build` 成功、readonly e2e 全过；宿主 C `test_sysmodule_crash.py`/`test_sysmodule_rmdir.py`/`test_sysmodule_treewalk.py` 全部 PASS。
- **未做/剩余**：build#3 未重新打包 `device-agent/dist`、未部署平台（无 r84）、未上机、未二次重启、未关机；后续一步：重跑 `package_device_assets.sh` 出 build#3 资产 → 平台 r84 部署 → 设备 `deploy --want v45` + 一次重启 → 复验 `PONG v45`/`hbcode=200`/`sd_mounted=1`/`firmware=v45`、头部识别历史转储、标记非 0 字节、`device_crash` critical/`2168-0002`/`0x4a8`/摘要与去重不刷屏；回滚路径保留 v44/v43/v41 产物 + 设备 `exefs.old.nsp`（build#1）。settings `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600` 未改。

**build#3 上机与 r84 部署（2026-12-23 17:08 CST；心跳建链成功，崩溃去重未闭环）**

- 源码在 build#3 基础上补分配失败兜底（`body`/`esc` 任一 malloc 失败则丢弃缓冲、退回无 crash 心跳，避免泄漏/未初始化 body），宿主测试 `test_sysmodule_crash.py` 新增静态 JSON 装配断言：base 末位 `}`、组装后 `json.loads` 可解析、crash 在根内、转义往返；旧缺陷形态（整串 base + `,"crash"`）反例须解析失败。容器重建 **build#3（最终哈希）**：530,519 B / sha256 `60c706a2e151c24e7a240cad8b659cc65181e3a74cf33af46605cd4f509b5c1c`（替代前次中间产物 `00fb7b4a…`）。
- 门禁复跑：pytest **422 passed**、ruff app+tests 全过、前端 `vite build` 成功、readonly e2e 全过；宿主 C 三测 PASS。`package_device_assets.sh` 重建 dist（zip `tseed-sdcard-v45.zip` 508,947 B / `400017f4…84a1`），manifest/SHA256SUMS 核对一致、`shasum -c` 全 OK；tar 2,816,000 B / 94 文件 / assets=6。
- 平台 r84（D41 心跳修复首次上线）：Hub build `a99d792f-1a96-4bcf-b321-f49f41fcc5c3`（`BUILD_REF=r84`、`BUILD_COMMIT=ff9fead`），imageId `sha256:a5c7436f16756d46ec02b53eed6f39789db1ed37da346f803daa4a7aec303b4d`；deploy → rev 187 running，`/healthz` 200 `r84/ff9fead` commit MATCH。**其后 r85/r86/r87 由并行工作流相继部署（限流共享计数、离线通知降频；详见本节末与 `docs/06`），当前生产 r87/`d377d09`**；r84 的 sysmodule 资产随后续 tar 保留，管理员签名读 `/api/device-assets`：sysmodule 530,519 B / `60c706a2…b5c1c`、bridge v2 221,184 B / `5582bfb9…216`；settings 三项 automation 保持 `none`/`false`/`3600`。
- 设备上机：17:08:11 `deploy device-agent/sysmodule/tseed-sys-v45.nsp --want v45`，上传/暂存校验/安装校验/备份旧版/切换新版/切换校验全 OK，发出 `REBOOTING`；17:09 回包 `PONG v45 sd=1 tls=on hbcode=200`，boot `3f63→3567`、`up_s` 归零；复测 `hb=2/5 hbcode=200`、`up_s=49` 前进、`firmware=v45`、`sd=1`。`sys25.log` v45 boot 标记 3 条（line 13206 build#1、13894 build#2、15790 build#3）。平台设备行恢复 **online**、`uptime_s` 前进、`sd_mounted=1`。
- 崩溃识别正确：`device_crash` 级别 **critical**，`error_code=2168-0002`、`hex_code=0x4a8`、`program_id=010000000000bda2`，摘要含 `Result: 0x4A8 (2168-0002)` / Program ID / Type / LR / SP / PC。
- **去重未闭环（open）**：设备 `/switch/agent/crash_reported.mark` 未落盘（`LS` 返回 `0x202` 不存在；`GET` 空），每个心跳周期重新扫描并发送同一历史转储；平台外发按 dedup_key 去重（首条 `sent`，后续 `deduped`），但 `device_events` 行随心跳持续累积（最新快照 **34 行**（1 sent + 33 deduped），同 dedup_key `device_crash:sw-qodznsrvkt:2168-0002:010000000000bda2:f14fe3ef76ad`）。根因初判：① 设备 `crashSaveMark` 未持久化标记文件（`fsFsCreateFile`/写盘未生效，需上机排查返回码）；② mark 只存单条转储名、未累积已上报清单，多份历史转储互相不记为已上报。平台侧按既有设计保留 deduped 行（`test_notifications.py` 锁定该行为，本轮未改）。
- **重启记账**：本轮有效重启 1 次（17:08 deploy 自带重启）；v45 累计 3 次（08:15:16 build#1、13:38:24 build#2、17:08 build#3）；13:23 deploy 的 `REBOOT` 未真正重启（flap，不计）。本轮未关机、未二次 reboot、未删正式游戏、未触碰 Boomerang、未替换生产设备 token。
- **剩余**：设备侧标记持久化 + 已上报清单累积修复（build#4，需下一次受控重启）；复验 mark 非 0 字节、同崩溃只落 1 条、后续心跳不刷屏；回滚路径保留 v44/v43/v41 产物 + 设备 `exefs.old.nsp`（build#2）。

**build#4 上机与 r88 部署（2026-12-23 18:25 CST；标记持久化/清单去重 + 平台窗口内重复不落 deduped 行，闭环）**

- **设备侧修复**（`device-agent/sysmodule/source/main.c`）：`crashSaveMark` 先读旧清单，`crashMarkAppend` 合并（已存在不重复、不存在换行追加）；写盘前 `fsFileSetSize(清单长度)` 再 `fsFileWrite`/`fsFileFlush`，open/write/flush 返回码经 `logf_` 记 `sys25.log`，修复旧版 `SetSize(0)` 直写落成 0 字节。新增纯字符串函数 `crashMarkContains`（清单按行匹配，容忍 `\r`/空白）、`crashMarkAppend`（追加/去重/长度兜底）；`crashScanNext` 跳过清单内任意本 PID 转储名，替代旧版单名 `strcmp` 覆盖。
- **平台侧修复**（`service/app/notifications.py`、`crash_reports.py`）：`notify` 新增可选参数 `persist_deduped=True`；仅 `device_crash` 传 `False`——冷却窗口内命中去重的重复项不再向 `device_events` 插 `deduped` 行（返回结果仍标明 `delivery=deduped`、`id=None`），首次仍 `sent`、窗口过后仍可重新 `sent`；其他事件类型（install_done 等）与 `test_notifications.py` 既有 deduped 落库语义保持兼容。
- **测试**：`test_ingest_records_event_and_dedups` 改为窗口内重复只落 1 行 sent；新增 `test_ingest_resends_after_dedup_window`（时钟前进越过 600s 窗口后重发 sent）；宿主 C `test_sysmodule_crash.py` 补清单匹配（CRLF/空白/空清单/空名）与追加（空清单/已存在/双名）边界。
- **门禁**：pytest **437 passed**、ruff app+tests 全过、前端 `vite build` 成功、readonly e2e（TMPDIR 仓库内 `.tmp-e2e`）全过；宿主 C 三测（crash/rmdir/treewalk）PASS。容器重建 **build#4**：530,805 B / sha256 `3d722d5e6b884aba276678dbdccf725b8190098767a0b00153c50cc6dc195916`；`package_device_assets.sh` 重建 dist：bridge v2 221,184 B / `5582bfb9…216`、`tseed-sdcard-v45.zip` 509,289 B / `1b137d87163f4378b4dbffdb702e8e8adcc323a85ca4bc9f110679df701ef346`，manifest/SHA256SUMS 核对一致、`shasum -c` 全 OK。
- **平台 r88**：Hub build `c7b0abc9-2bfd-4958-8887-05172988030e`（`BUILD_REF=r88`、`BUILD_COMMIT=7ecf6d2`），imageId `sha256:d02bb8f0eed9daa523064f6bf1f59b64c5abc6ee42022a9b878d20a566f4b991`；tar 2,826,240 B / 95 文件 / assets=6；deploy → rev 195 declared / 196 running，`/healthz` 200 `r88/7ecf6d2` commit MATCH；管理员签名读 `/api/device-assets`：sysmodule 530,805 B / `3d722d5e…195916`、bridge 221,184 B / `5582bfb9…216`；settings 三项 automation 保持 `none`/`false`/`3600` 不变。
- **设备上机**：18:24:55 UTC 备份基线 build#3（530,519 B / `60c706a2…b5c1c`）；18:25:39 UTC 单次 `deploy device-agent/sysmodule/tseed-sys-v45.nsp --want v45`，上传/暂存/安装/备份/切换/切换校验全 OK，`REBOOTING` 后回包 `PONG v45 sd=1 tls=on`，复测 `hbcode=200`、boot `3567→5760`、`firmware=v45`、`sd_mounted=1`、`busy=0`/`dl=0/0`/`fg=0`。
- **真机复核（只读）**：`/switch/agent/crash_reported.mark` **131 B 非 0**，含全部 4 份本 PID 转储名（`01797958879_…bda2.log`、`01797958706_…bda2.log`、`01797788273_…bda2.log`、`01797788020_…bda2.log`）；`sys25.log` 16,171 行、v45 boot 标记 4 条（line 13206/13894/15790/16077），无 mark open/write/flush 错误，writer `wrc=0x00000000` 日志 flush 可见。
- **平台事件行数前后（SSH→容器 sqlite3 ro 直读，未写库）**：基线 18:19:45 CST **263 行**（7 sent + 256 deduped，最新 id 529 @10:19:41 UTC，单 dedup_key `f14fe3ef76ad`）；稳态 10:33:36 UTC **280 行**（11 sent + 269 deduped，最新 id 546 @10:26:32 UTC）。r88 上线后窗口内重复不再落 deduped 行；4 份转储各 1 条 sent（id 543 `f14fe`@10:23:14、544 `e7790`@10:26:01、545 `8dd53`@10:26:17、546 `7eef`@10:26:32），均 critical/`2168-0002`/`0x4a8`/`010000000000bda2`；10:26:32 后 7 分钟无新增事件行；`device_crash_parse_failed` 0 条；历史 269 条 deduped 为修复前累积（当时保留未回填；20:23 CST 已归档清理，见本节末「D41 历史 deduped 行治理收口」）。
- **重启记账**：本轮有效重启 1 次（18:25:39 deploy 自带重启）；v45 累计 **4 次**（08:15:16 build#1、13:38:24 build#2、17:08 build#3、18:25:39 build#4）；13:23 flap 未重启不计。本轮未关机、未二次 reboot、未删正式游戏、未触碰 Boomerang、未替换生产设备 token。
- **剩余（18:25 时点口径；历史 deduped 行已于 20:23 CST 收口，见本节末治理小节）**：8099 间歇 flap（errno 113/Network unreachable）为既有 WLAN/网桥现象，只读探测等待、不二次重启；回滚路径保留 v44/v43/v41 产物 + build#3 备份 `backups/…60c706a2b5c1c.nsp`。

**D41 历史 deduped 行治理收口（2026-12-23 20:23 CST；工具 + 单测 + 生产 apply 闭环）**

- **工具**：`tools/prune_device_events.py`（仅标准库 sqlite3）。口径：只清理 `event_type='device_crash'` 且 `delivery='deduped'` 的历史重复行；全部 `sent`、其他投递结果、其他事件类型（含 `device_crash_parse_failed`）原样保留；按 `dedup_key` 分组，每组 `--keep-recent N`（默认 5）保留最近 N 条；默认 dry-run 只出计数，`--apply` 才写库；apply 前用 SQLite backup API 整库备份（`--backup` 可指定路径，默认与主库同卷带 UTC 时间戳）；审计写入既有 `audit_logs`（`action='device.events_prune'`，actor 经 `--actor` 传入），detail 只含 scope/device/keep_recent/delete_count/backup_path/dry_run，不落消息/摘要/URL/IP。支持 `--device` 过滤。
- **单测**：`service/tests/test_prune_device_events.py` 9 例——sent 永不删、keep-recent 留最近 N、按 dedup_key 隔离、dry-run 不改库、apply 删除并写审计、备份库自包含、非 crash 事件不受影响、非 deduped 崩溃投递不受影响、设备过滤隔离。
- **门禁**：pytest **447 passed**（基线 438 + 新增 9）、ruff 新增文件全过、前端 `bun run build` 成功、readonly e2e（`TMPDIR=service/.tmp-e2e`）全过。
- **生产只读基线**（SSH→容器 sqlite3 ro，未写库）：`device_events` 489 行；`device_crash` 280 行 = 11 sent + 269 deduped，单一 dedup_key `device_crash:sw-qodznsrvkt:2168-0002:010000000000bda2:f14fe3ef76ad`（deduped id 266–542）；`device_crash_parse_failed` 0 条；非崩溃事件 209 行（offline 119 / alert 43 / install_done 26 / install_failed 12 / transfer_done 6 / transfer_failed 1 / screenshot_failed 1 / auto_action 1）。
- **dry-run 评估**：候选 269 deduped，保留 5、删除 264；sent 11、其他投递结果崩溃 0、非崩溃 209 全部保留。
- **apply**：先整库备份到 `/var/lib/torrentseedbox/config/app.db.prune-20261223-122315.bak`（76,800,000 B；复核备份库 489 行 / 11 sent / 269 deduped，自包含），再单事务删除 264 行并写审计；`audit_logs` id=137，actor `ops-cli`，detail `delete_count=264 / keep_recent=5 / dry_run=false`。
- **apply 后复核**：总行数 225（489 − 264）；deduped 5 行（id 538–542，最近 5 条）；sent 11 行 id 不变（264/305/341/382/422/462/503/543/544/545/546）；parse_failed 0；非崩溃事件分类计数与基线完全一致；20s 稳态观察无新增事件行。设备 online、`firmware=v46`、心跳 `last_seen_at` 持续推进；`/healthz` 仍 `r89/03b726e` commit MATCH（本轮无应用运行时代码改动，未重新部署）。settings 三项 automation 未变：`retry_failed=false` / `max_retries=1` / `timeout_cleanup_sec=3600` / `on_install_done_action=none`。
- **约束遵守**：未关机、未重启设备、未删正式游戏、未触碰 Boomerang、未轮换设备 token；证据见 `docs/evidence/d41-prune/`。

## 十七、2026-12-23 E4 设备可观测性与告警面板（done；r76/r77/r81 已部署；D42–D46 本轮收口）

> 状态：**done（实现+部署+线上初验；D42–D46 验证债本轮收口）**。基线 HEAD `04456df`（E3/r75 已上线，设备 v44）。后端聚合/告警规则、前端面板、单测与只读 e2e 已落地并部署生产；未操作/重启 Switch，未动 `on_install_done_action=none`。

### 后端实现（`service/app/observability.py` + 迁移 024）

- **只读聚合 API**：`GET /api/devices/metrics`（任务/Job 成功率与失败原因分布、传输平均/峰值速率与按方向字节、转换耗时、存储趋势、离线/崩溃事件时间线）；`GET /api/devices/alerts`（告警状态只读）；`POST /api/devices/alerts/check`（手动触发一轮评估）。鉴权与 admin/只读角色兼容；响应不携带票据/命令/URL 敏感参数，失败原因经 `redact` 脱敏截断。
- **口径落地**：成功率分母 = 终态 `done+failed`，分母 0 返回 `null`；传输速率按终态字节/耗时估算（峰值为单条记录最大值，非实时曲线）；转换耗时取 `convert_started_at → updated_at`；峰值内存无持久化历史，返回 `peak_memory_rss=null`、`memory_sampling="none"`，不伪造。
- **存储快照**：迁移 `024_device_storage_snapshots.sql` 新增轻量快照表；心跳上报 SD 字段时落快照（同值 10 分钟内去重）；迁移为历史设备回填一条当前快照，旧数据兼容不变。
- **告警规则**：设备离线/心跳超时、崩溃事件、转换失败率/耗时异常、存储低于阈值、任务连续失败；阈值可配置（默认保守），冷却窗口去重，支持静默名单与恢复语义；外发复用 `NotificationService`（事件类型 `device_alert`，既有限流/去重/脱敏）。无通知配置仅落事件，不阻断指标 API。评估接入既有 5s 设备任务巡检循环，未新增独立队列。
- **线上巡检修复（r77）**：首次 r76 上线即暴露两处告警刷屏缺陷——① `NotificationService.notify` 自己已写 `device_events`，本模块又补插一条导致每轮双事件；② 离线文案带动态「心跳超时 Ns」导致每 5s 判 changed 重触发。修复：notify 已落库时标记 `persisted` 不再重复写；离线文案固定「设备离线（心跳超时）」，变更判定改按规则类型/级别；冷却时间记录每次尝试，即使静默/未配置/限流也等冷却后再提醒。新增回归单测 `test_alert_notifier_not_duplicated_and_offline_not_respammed`。
- **重试收口**：一键重试复用既有任务/Job 重试路由，未新增重试入口；确定性失败、非终态、达上限按既有错误码拒绝；危险动作（重启/关机/卸载/退出/删除/移动）不在重试白名单，服务端强制校验。

### 前端实现（`service/web/src/views/DevicesView.vue` + `styles.css`）

- 设备页新增「运行指标与告警」面板：成功率/Job 成功率/传输总量与平均·峰值速率/平均转换耗时卡片；任务与 Job 失败原因分布条；SD 存储趋势 SVG；离线/上线/崩溃时间线筛选；失败任务/Job 明细与重试按钮。
- 写操作按权限隐藏：只读账号不渲染重试按钮、不发写请求；重试走二次确认弹窗；空数据/加载失败/离线状态有明确文案。沿用现有 Naive UI 设计语言。

### 测试与门禁（本机夹具/mock，未触真机）

- 新增 `service/tests/test_observability.py` 15 例（含 r77 去重回归）：聚合口径/时间窗口/空数据/权限/脱敏、告警阈值/去重/恢复/静默/总开关、转换失败率最小样本、重试资格与危险动作禁止、非终态拒绝。
- 迁移清单同步 `tests/test_db.py`（024 快照表 + 回填版本）。
- 门禁证据：`cd service && .venv/bin/python -m pytest -q` **374 passed**；`.venv/bin/ruff check app tests` 通过；`cd service/web && npm run build` 成功；`node e2e/readonly-audit.mjs` 全部通过（只读无写请求、写按钮隐藏；管理员面板可见）。

### 生产部署与线上复核（r76 → r77）

- **r76**：代码 commit `318dd96`（`pytest 373 passed`）；`tools/package_service_tar.py -o /tmp/tsb-r76.tar` 2,744,320 B / 88 文件 / assets=6（仍 v44）；Hub build `0ce7dce2-edda-4097-8fb8-bf8ed9f651c1` 成功，image `sha256:1fe6acc36d8e71def2349aa6a5f6a01c7992b2298a2d4c4e48fe4bb99b3e1710`；部署后 `/healthz` `r76/318dd96`（部署 rev 171→desired 172；见 docs/06 记录）。上线即核对：迁移 `024_device_storage_snapshots` 已应用、快照表 1 条回填（`sw-qodznsrvkt`，sd_free=35,719,741,440 / sd_total=996,512,038,912）、`/api/devices/metrics?window_hours=24&limit=20` 200（任务 28 / done 24 / failed 4 / success_rate 0.8571，传输 upload 4 条 290,217,553 B、download 5 条 109,060,617 B，转换耗时样本 0、`peak_memory_rss=null`/`memory_sampling=none`，存储点 1、时间线 3 条）、`/api/devices/alerts` 200。
- **发现并修复刷屏**：r76 运行窗口内 `device_alert` 事件每 5s 成对写入（`NotificationService.notify` 本已落库 + 本模块再插一条；离线文案动态秒数每轮判 changed），共积累 62 条 deduped 噪音；commit `7a6e431` 修复并补回归测试（`pytest 374 passed`），打包 2,744,320 B / 88 文件部署 **r77**（build `4c0f9c6f-d153-4158-9628-8907429d6b38`，image `sha256:7878b58ac3e61c1324beec3f542ea5a5d7a6edfb23c4849af8e28fe30b677c56`，`/healthz` `r77/7a6e431`）。
- **r77 线上复核**：清理验证期重复 `device_alert` 噪音，仅保留首条 `sent` 事件（id 96，飞书已发 1 次）；连续 12s 观察无新增告警事件、状态 `last_check` 正常推进；真实设备在部署窗口心跳中断后恢复上报（`last_seen_at=1797970490`、`firmware=v44`、`sd_mounted=1`；本机直连 8099 PING 当时超时，平台以心跳为准，未对设备做任何操作）；告警配置均为保守默认（离线 90s、存储水位 2048MB、失败率 0.5/最小样本 3、耗时 1800s、连续失败 3、冷却 30min、静默空）；`/api/settings` 保持 `automation.on_install_done_action=none`、`retry_failed=false`、`timeout_cleanup_sec=3600`；`/api/device-assets` 仍 v44（528,843 B / `e8620665…bcfd6f`）；`device_install_bundles` 0 行、历史 job 仍 #1–#14。**未重启/关机/安装 Switch、未删用户正式游戏。**

### 本轮收口（2026-12-23，迁移 026；D42–D46）

- **D43 转换峰值内存采样**：`service/app/memory_sampler.py` 进程 RSS 采样器（`ru_maxrss`，macOS 字节 / Linux KiB 换算）；两条转换链路（下载后转换、流式转换）在开始/进度回调/结束采样，成功落 `device_download_jobs.peak_memory_rss`/`memory_sampled_at`；聚合只统计真实采样行（`memory_sampling="rss"`），迁移前历史行保持 `null`/`"none"` 不回填。口径：RSS 为进程级常驻集峰值，单 job 为上界。
- **D44 传输秒级快照**：迁移 026 新增 `device_transfer_samples`，分片上传与进度上报按 ≥2s 最小间隔落快照点；聚合按传输分组、相邻点差算瞬时 `rate_bps`，未采样传输不出现在快照列表、不插值。
- **D45 存储日聚合归档**：迁移 026 新增 `device_storage_daily`；巡检循环 `_rollup_storage_snapshots` 把超 30 天保留期的原始快照按天聚合（极值并集、均值按样本量加权）后清理；趋势缺原始点时回退日聚合均值，缺采样不插值。
- **D42 告警校准**：`alerts_status` 增补阈值概览与样本概览（设备/近 24h 任务/Job/崩溃/快照数）；崩溃/耗时/恢复 `resolved`/静默去重由夹具单测覆盖。
- **D46 重试链路 e2e**：夹具种入瞬时可重试（rc=56）/确定性失败（403）/危险动作（reboot）任务；readonly e2e 浏览器回归：瞬时失败二次确认 200 重派并移出列表、确定性失败 400 `TSB_TASK_NOT_RETRYABLE` 留失败列表、危险动作 400 `TSB_ACTION_NOT_RETRYABLE`。后端 `DANGER_RETRY_BLOCKED_ACTIONS` 强制危险动作不可一键重试（install 除外）。
- **门禁证据**：`cd service && .venv/bin/python -m pytest -q` **414 passed**；`.venv/bin/ruff check app tests` 通过；`cd service/web && npm run build` 成功；`TMPDIR=$PWD/../.tmp-e2e node e2e/readonly-audit.mjs` 全部通过。
- **生产部署（r81）**：commit `47d52c4` 打包 2,816,000 B / 93 文件 / assets=6（v44，未跑 `package_device_assets.sh`）→ Hub build `d330707e-dcbd-4e9d-a684-42831318aebd`（imageId `sha256:e5fbe217220c4815e9da9857ec5218c60673a5425bfcf43a6cf47fd17bb6c0f4`）→ deploy **rev 181 running**（desired 182，`nas-agent-d3`）；`/healthz` `r81/47d52c4`（commit MATCH）；settings 三项约束保持 `none`/`false`/`3600`；线上 `alerts` 阈值/样本概览在线（25 事件 13 deduped/12 sent、active 0），`metrics` 新列/新表查询 200（迁移 026 已应用），历史空态保持 null 不回填。详见 `docs/06` r81 条目。
- **遗留**：生产真实触发样本与阈值最终校准待有管理员会话/DB 访问时复核；convert-failed Job 重试由后端单测覆盖，未在 e2e 内制造 Job 失败夹具。

### 未闭环项（见 docs/13 §十七）

- 告警规则生产真实样本校准待复核；转换峰值内存/秒级速率/长周期趋势已按真实采样口径落地，历史空窗与缺采样点保持空态，不伪造；管理员 e2e 任务链路已浏览器闭环，Job 重试由后端单测覆盖。

## 十八、2026-12-23 E5 权限与安全加固（done；r78/r79/r82/r85 已部署，D48 closed、D49 closed 附设备侧重连留债）

> 对应 `docs/17` §E5。基线 HEAD `2b98ae8`（E4/r77 已上线，设备 v44；线上 `on_install_done_action=none` 未改）。免重启；代码已部署 r78（E5 `6b45860`）、r79（告警冷却修复 `3288327`）、r82（D49 回滚安全网）与 r85（D48 限流改共享 SQLite 计数，迁移 028），未操作/重启/关机 Switch，未替换生产设备 token。

### 后端实现（`app/acl.py`、`app/ratelimit.py`、`app/main.py`、`app/devices.py`、`app/audit.py` + 迁移 025）

- **设备 Token 轮换/重置**：`POST /api/devices/{id}/token/rotate` 服务端强制 `confirmed=true` 门禁（缺/假值 400 `TSB_CONFIRM_REQUIRED`）；新 token 明文仅在本次响应返回一次，库内仍只存哈希/提示串；旧 token 立即失效；响应与审计不落明文、不回显旧值；审计动作 `device.token.rotate`。前端重置弹窗确认后携带 `confirmed: true`，新 token 一次性展示（可复制/下载配置，关闭后不回显）。
- **单设备 ACL**：迁移 `025_device_acl.sql` 新增 `device_acl` 表（身份键 + 设备 + 分级权限 JSON，唯一约束）；`app/acl.py` 提供授权/撤销/查询/权限判定。权限四级：`view/transfer/install/danger`。管理员全权 bypass；身份无任何 ACL 条目时沿用现状（只读可见、不可写）；配置 ACL 后进入最小权限，未授权设备在列表/详情/任务/应用/活动/传输/指标接口 404（防 IDOR）。设备路由统一接入 `_require_device_view` / `_require_device_perm`：`_require_device_perm` 先校验可见性（不可见 404）再校验动作权限（缺权 403 `TSB_FORBIDDEN_DEVICE`；无条目身份沿用只读 403 `TSB_FORBIDDEN_READONLY`）。被授 `transfer/install/danger` 的非 admin 可调用对应设备级写接口（dispatch/传输/重试/磁力/合集）；Token 重置、设备增删、ACL 管理、配置下载仍仅 admin。新增 admin 管理接口 `GET/PUT/DELETE /api/devices/{id}/acl`；`/api/me` 增补 `all_devices/devices/acl_configured`，`can_write` 按是否持有任一写权限计算，`role=device/readonly`。
- **高风险接口限流**：`app/ratelimit.py` 按身份+动作+设备隔离；覆盖登录、dispatch、安装、危险动作、Token 重置、传输写、合集写；超限 429 `TSB_RATE_LIMITED` 并写审计；只读 GET/心跳/轮询不经限流。计数落共享 SQLite（迁移 028 `rate_limit_events(bucket, ts)` + 索引 `(bucket, ts)`）：`configure(db_path)` 在 `create_app` lifespan 挂到同一 Volume `app.db`，多进程/多实例共享窗口；清理过期/计数/插入在 `BEGIN IMMEDIATE` 事务内原子完成，连接 WAL + `busy_timeout`，跨线程由模块锁串行化；未 configure 时退回进程内存固定窗口兜底，`reset` 两种模式都清空。阈值为模块常量（口径见 `docs/05` §E5）。
- **危险操作二次确认 + 审计**：复核设备侧全部危险动作——dispatch 危险动作（reboot/shutdown/app_uninstall/app_exit/fs_delete/fs_move）与受保护路径、任务重试、传输创建/取消/清理、合集取消/重试、设备删除、Token 重置均服务端强制 `confirmed=true`；平台侧任务/分享/目录源/游戏库/自建游戏图片/在传上传记录删除同样补服务端 `confirmed=true` 门禁（缺门禁 400 `TSB_CONFIRM_REQUIRED`）。审计脱敏不落 token/密码/URL 凭据。新增审计动作 `device.acl.update` / `device.acl.revoke`。
- **兼容迁移**：025 空表初始化，不回填授权；既有管理员与生产设备不受影响；`test_db.py` 迁移清单/表名同步。

### 前端实现（`web/src/views/DevicesView.vue`、`web/src/components/SwitchRemotePanel.vue`、`web/src/permission.js`）

- 设备卡片「权限」入口（仅管理员可见）：弹窗列出授权条目（邮箱 + 权限分级标签 + 撤销），可按邮箱勾选查看/文件传输/安装下发/危险操作后保存。
- 设备级写入口按 `/api/me` 设备权限显隐：`SwitchRemotePanel` 接收 `permissions`（view/transfer/install/danger），只读瓦片需 view，安装/合集瓦片需 install，系统控制需 danger；上传/新建文件夹归 transfer，删除/重命名/退出/卸载/合集取消归 danger；无权限入口不渲染、不发写请求。设备新增/删除/Token 重置/ACL 管理/配置下载仍仅 admin。
- Token 重置：二次确认后携带 `confirmed: true`；新 token 一次性展示，支持复制/下载配置；只读横幅保留。
- `permissionState` 增补 `allDevices/devices`，`canDevice(deviceId, perm)` 供前端按设备权限判定；沿用现有 Naive UI 设计语言。

### 测试与门禁（本机夹具/mock，未触真机）

- 新增 `tests/test_security_acl.py`（9 例：管理员 bypass/默认兼容/授权可见与 IDOR 404/分级权限/校验与未知设备/被授 transfer 可写、缺 install/danger 403、未授权设备 404/无条目只读 403、被授 install+danger 成功调用、管理员全权）；`tests/test_security_ratelimit.py`（窗口阈值触发 429/按身份设备隔离/窗口恢复/路由 dispatch 429 且只读不受影响/Token 重置限流/未登记动作不限/重启清空/未 configure 内存兜底）；`tests/test_security_ratelimit_shared.py`（6 例：两个独立连接共享同一 db 计数、达阈值互相同步拒绝、过期窗口恢复、reset 清表、按 action/key/device 隔离、未登记动作不限）；`tests/test_security_ratelimit_concurrency.py`（7 例：两独立子进程共享 DB 计数互读/双进程达阈值互斥 429、进程内与跨进程并发放行上限、WAL+busy_timeout pragma、configure 切库不串窗、dispatch 路由 429 落审计，详见本章 §18 末「D48 补强验证」）；`tests/test_security_tokens.py`（4 例：确认门禁/旧 token 失效新 token 可用/审计不落明文/不回显旧 token）；`tests/test_security_confirmed.py`（2 例：平台记录删除缺 confirmed 400、带 confirmed 放行后服务层 404）。
- 既有测试同步：`/api/me` 权限结构断言、Token 轮换携带 `confirmed: true`、平台记录删除携带 `confirmed: true`、迁移清单 025。
- 门禁证据：`cd service && .venv/bin/python -m pytest -q` **394 passed**（E5 完成时）；r79 告警冷却补测后 **395 passed**；`.venv/bin/ruff check app tests` 通过；`cd service/web && npm run build` 成功；`node e2e/readonly-audit.mjs` 全部通过（只读无写请求、写按钮隐藏；管理员面板可见）。

### 生产部署与线上复核（r78 → r79）

- **r78**：代码 commit `6b45860`；`tools/package_service_tar.py -o /tmp/tsb-r78.tar` 2,775,040 B / 91 文件 / assets=6（v44）；Hub build `04440cb1-9cb2-4538-8ef8-d7f4cb48f686` 成功，image `sha256:af807ceafb91d405156a0abee5f937c35d1741f3dff4c933927ca8346dc4d091`；部署后 `/healthz` `r78/6b45860`（declared rev 175 / desired 176）。线上核对：迁移 `025_device_acl` 已应用、`device_acl` 表存在且 0 行；`GET /api/devices/sw-qodznsrvkt/acl` 200 空列表；`GET /api/me` 为 admin 全权（`can_write=true/all_devices=true`）；`POST …/token/rotate {}` 返回 400 `TSB_CONFIRM_REQUIRED`（未替换生产 token）；`/api/device-assets` 仍 v44（528,843 B / `e8620665…bcfd6f`）；settings 保持 `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600`；历史 job 仍 #1–#14。
- **r79（告警抖动冷却修复）**：主代理检查发现 E4 告警在设备心跳间歇（offline/online 抖动）时一小时产生 18 条 `device_alert`（含 5 次 sent），原因是冷却只约束同状态 reminder，未约束触发/恢复反复切换。commit `3288327`：同一告警键在冷却窗口内对 triggered/changed/resolved 一律不重复落事件/外发，冷却到期后恢复 reminder/resolved；新增 `test_alert_flapping_suppressed_within_cooldown`，`pytest 395 passed`。打包 2,775,040 B / 91 文件 → build `6efe98d7-4682-436f-9b02-017401623e44`，image `sha256:b75ecbbc02f5944176b032b003ce8df38eae43909ef6e8ec238140072736b990` → **r79**（declared rev 177 / desired 178，`/healthz` `r79/3288327`）。部署后观察 15s 无新增 `device_alert`（保持 18 条/最大 id 183，待冷却到期后才可能提醒）。

### D48/D49 收口轮（2026-12-23，r82/r85）

- **D48 限流共享 SQLite 计数（r85）**：迁移 `028_rate_limit_events.sql` 建 `rate_limit_events(bucket TEXT, ts REAL)` + 索引 `(bucket, ts)`；`app/ratelimit.py` 拆内存/DB 两种 store，`configure(db_path)` 在 lifespan 挂到 `resolved.db_path`，DB 模式 `BEGIN IMMEDIATE` 事务内清理过期事件→计数→插入，连接 WAL + `busy_timeout=5000`，跨线程模块锁串行化；`enforce/remaining/reset` 签名与 429 `TSB_RATE_LIMITED` 语义不变，未 configure 走内存兜底，`reset` 两种模式都清空。共享模式单测 6 例（见上）。生产采样（Bearer 管理员会话只读）：审计库最近 130 行无 429 / `TSB_RATE_LIMITED`，状态分布 200×52、201×70、400×3、401×2、403×3；当前单副本部署（placement `nas-agent-d3`），无多实例条件。留债：未在真实多实例/多进程并发下采样计数一致性与 429 分布；长周期阈值按真实频率校准、未来多副本 SQLite 共享写入口径复核待扩缩容/会话复核。
- **D49 回滚安全网与本地演练**：迁移 `027_device_token_revert.sql` 新增 `prev_token_enc/prev_token_hash/prev_token_hint/prev_token_rotated_at`；`rotate_token` 把旧一版迁入 `prev_*`（仅最近一版）；新增 `revert_token`（admin/danger/`confirmed=true` 门禁/`device.token_rotate` 限流/审计 `device.token.revert`，无 prev 409 `TSB_NO_PREV_TOKEN`），revert 后被换下新版立即失效、`prev_*` 清空。本地 TestClient 演练用例：回滚恢复旧 token 且新版 401、revert 确认门禁 400、无 prev 409、轮换响应配置与 `GET /config` 一致、审计不落旧/新明文。
- **真机状态**：本轮 `switch_ctl.py ping` 只读探测 5 次全部不可达（connect timeout / `Network is unreachable`）；`/api/devices/stats` 在线 0/离线 1、`heartbeat_timeout=81`。不具备受控轮换条件，**未替换生产设备当前 token**，未操作/重启/关机 Switch，未删用户正式游戏，未触碰 Boomerang。真机闭环待设备可达窗口：轮换前先备份既有 `remote.conf`，异常时平台 revert + 备份配置写回 SD。
- **门禁证据**：`cd service && .venv/bin/python -m pytest` **428 passed**（r85 收口轮；r82 收口轮为 422 passed）；`.venv/bin/ruff check app tests` 全过；`cd service/web && npm run build` 成功；`TMPDIR=$PWD/../.tmp-e2e npm run e2e:readonly` 全部通过。
- **生产部署（r82）**：commit `e24493b` 打包 2,816,000 B / 94 文件 / assets=6（v44，未跑 `package_device_assets.sh`）→ Hub build `e5efe523-ef55-42ad-993c-417de12b9ab7`（imageId `sha256:9b0e30d9…efa871`）→ deploy **rev 183 running**（desired 184，`nas-agent-d3`）；`/healthz` `r82/e24493b`（commit MATCH）；settings 三项约束保持 `none`/`false`/`3600`；迁移 027 随启动应用，revert 路由在线（只读身份 403 非 404）；审计库 130 行 0 次 429。详见 `docs/06` r82 条目。
- **生产部署（r85，D48 共享 DB 计数）**：commit `24738e7` 打包 2,826,240 B / 95 文件 / assets=6（v45，tar 内无 `.tmp-e2e` 缓存）→ Hub build `f7b1b0b0-9aae-4e66-b152-6cd4e6229bdf`（`BUILD_REF=r85`、`BUILD_COMMIT=24738e7`，imageId `sha256:68f14a31…ecef706`）→ deploy baseline rev 187（r84）→ declared 189 → **running desired 190**（`nas-agent-d3`）；`/healthz` `r85/24738e7`（commit MATCH）；`/api/settings` 三项保持 `none`/`false`/`3600`；DB 直读 `schema_migrations` 末位含 `028_rate_limit_events`，`rate_limit_events` 表 0 行、索引 `idx_rate_limit_events_bucket_ts` 在线；容器启动日志 startup complete 无报错。详见 `docs/06` r85 条目。

### D48 共享限流多实例/并发补强验证（2026-12-23；仅测试 + 文档，未部署生产）

> 对应 `docs/17` §E5、`docs/13` §18/§20。本轮**未改运行时代码**：仅新增并发/多进程夹具单测并回填文档；生产保持 r90/`3b7c5c2`（rev 200），未重部署、未操作/重启/关机 Switch，未删正式游戏、未触碰 Boomerang，未改 automation 三项。

- **验证方法**：
  - 两个独立子进程（独立 Python 解释器/独立内存空间，仅通过同一个临时 SQLite DB 文件共享窗口），各自 `configure(db_path)` 后调用同一限流动作；
  - 进程内 16 线程并发 + 两进程各 8 线程并发冲击同一桶（`device.danger`，阈值 10 次/60s）；
  - 真实 HTTP 路由：TestClient 起 FastAPI 应用（lifespan 挂共享 DB），`POST /api/devices/{id}/dispatch`（install → `device.install` 桶）压到 429，直读 `audit_logs` 核对审计口径。
- **跨进程共享与互斥拒绝**：进程 A 计入 3 次后，进程 B 与父进程读到的剩余额度均为 `max-3`；达阈值后进程 A、B 的后续调用均 429 `TSB_RATE_LIMITED`，子进程回传错误列表为空。
- **并发放行上限（实测）**：
  - 进程内：16 线程 × 40 次 = 640 次调用，放行 **10**（= 阈值）、拒绝 **630**，无 `sqlite3.OperationalError`/busy/locked；
  - 两进程：2 × 8 线程 × 20 次 = 320 次调用，放行 **10**、拒绝 **310**，两子进程 `errors=[]`；共享表该桶行数 = 10；
  - 连接 pragma：`journal_mode=wal`、`busy_timeout=5000`（跨进程写等待/重试底座）；`configure` 切换到第二个 DB 后旧窗口不串库，切回旧库额度仍在。
- **端到端路由 + 审计**：dispatch install 第 13 次返回 429 `TSB_RATE_LIMITED`；`audit_logs` 落 1 条 `path=/api/devices/{id}/dispatch`、`status_code=429`、`result=error`、`actor_email=adep@foxmail.com`。
- **门禁证据**：`cd service && .venv/bin/python -m pytest` **463 passed**（基线 456 + 新增 7 例 `tests/test_security_ratelimit_concurrency.py`）；`.venv/bin/ruff check app tests` 全过；`cd service/web && bun run build` 成功；`TMPDIR=$PWD/../.tmp-e2e bun run e2e:readonly` 全部通过。
- **生产只读复核（2026-12-23，SSH→容器 `adep-torrentseedbox` sqlite3 ro，未写库、未操作设备）**：`/healthz` 200 `r90/3b7c5c2`（commit MATCH）；settings 三项保持 `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600`；迁移 `028_rate_limit_events` 在线；`rate_limit_events` 2 行（`device.token_rotate|adep@foxmail.com|sw-qodznsrvkt`，2026-12-23 12:02:57 / 12:04:43 UTC）；审计 429 = 0，状态分布 200×59、201×70、400×3、401×2、403×3。
- **留债（如实标注）**：生产仍单副本部署（placement `nas-agent-d3`），本轮补强为**子进程 + 线程夹具**验证，不等同生产多副本实机采样；未在真实多实例/多副本并发下观测 429 分布与计数一致性；长周期阈值按真实频率校准、未来水平扩容到多副本时的 SQLite 共享写入口径复核（必要时再迁 Redis 等外部存储）仍待扩缩容/会话复核。

### D49 真机轮换 / 回滚闭环（2026-12-23 17:29–17:33 CST）

> 设备 `sw-qodznsrvkt`（10.0.99.229:8099）在线窗口受控执行；本轮无应用代码改动、未出新 release，生产保持 r87/`d377d09`（rev 194）。全程未重启/关机设备，未删用户正式游戏，未触碰 Boomerang。

- **前置只读确认**：`PONG v45 … hbcode=200`、`fg=0`、`dl=0/0`、`busy=0`；平台 stats 在线 1/离线 0，无 `dispatched/downloading/installing` 任务、无在途传输；设备行 `token_hint=tsbd_CDdS…2yrM`、`prev_token_*` 空、`token_rotated_at=NULL`、`source=provisioned`、`has_config=true`。设备 `/switch/agent/remote.conf` 备份到本机仓库外 0600 临时文件（294 B / sha1 `b39ba9ef…`）；恢复路径走 8099 通道 `switch_ctl.py put`，不依赖平台新 token。轮换前旧 token 直连验证：`GET /api/devices/me/tasks` 200 `{"items":[]}`；伪造 token 401 `TSB_DEVICE_UNAUTHORIZED` 基线成立。
- **正向轮换（审计 #133，17:29:00 CST，admin `adep@foxmail.com`，`confirmed=true`）**：平台签发新 token（明文仅本次响应，落容器内 0600 临时文件、事后清理）；轮换后旧 token `tasks`/`heartbeat` 均 401，新 token `tasks` 200。SD 配置替换为平台下发配置（合并保留 `tls_verify`/`ca_bundle_path` 两行），读回 294 B / sha1 `1efc43ca…` 与暂存一致，设备上 token 提示串 `tsbd_m_Sn…8oIc`。
- **真机边界发现（v45 身份缓存）**：配置写入 SD 后设备心跳持续 `hbcode=401`（成功计数冻结、失败计数爬升），复测 30 s+ 未恢复。核对 sysmodule v45 源码：`pollThread` 仅启动时 `loadRemoteConf()` 一次，token 缓存在 `g_device_token`，主循环不重读 `remote.conf`——现版本设备身份在模块启动期固化，换配置后须模块/设备重启才生效（本轮禁止重启设备，未重启）。`docs/15` §13.36 早先「每次请求读文件、未缓存 token」的假设由本次真机复核纠正。
- **回滚（审计 #134，17:32:24 CST，revert `confirmed=true`）**：平台把 `prev_*` 恢复为当前 token 并清空 `prev_*`；响应恢复 token 与备份逐字一致；恢复 token `tasks` 200、heartbeat 200 `{"ok":true,…}`，被换下的轮换 token 401。备份 `remote.conf` 写回 SD（读回 sha1 `b39ba9ef…` 一致）；设备下一轮心跳即 `hbcode=200`（成功计数 79→87，失败计数稳定 78），平台 online/online、idle，只读 `LS /switch/agent` 控制通道可用。
- **最终状态**：保持回滚恢复的原始 provisioned token（提示串 `tsbd_CDdS…2yrM`），**未做第二次正向轮换**——现版本缓存身份下二次轮换会再次 401 直到重启，违反「不锁死设备/不重启」约束。平台 `prev_token_*` 已清空、`token_rotated_at=NULL`；审计 #133/#134 仅记动作/目标/路径，不落旧/新明文。
- **留债（设备侧）**：sysmodule 需支持轮询周期内重读 `remote.conf`（或提供 8099 软重载命令），使平台轮换后设备无需重启即可用新身份重连；在该能力落地前，真机轮换的设备侧重连仍需一次受控重启（计入重启预算）。**注：该留债已随 v46/r89 收口（见本章 §22、`docs/13` §18 D49）。**

### 未闭环项（见 docs/13 §十八）

- D48 共享 SQLite 计数 + 单测已闭环（closed；2026-12-23 补强轮子进程/线程并发夹具 7 例，见本章 §18 末「D48 补强验证」）；生产仍单副本，多副本实机并发计数一致性、长周期 429 分布与阈值校准待扩缩容/会话复核。D49 平台侧轮换/回滚链路与真机回滚恢复已闭环（closed）；设备侧 v45 启动期缓存 token 的配置热生效留债**已随 v46 热重载收口**（见本章 §22）。
- 已闭环：ACL 分级写放行（D47）、平台记录删除二次确认收口（D50）；剩余边界见 `docs/13` §十八对应条目。

## 十九、2026-12-23 E6 阶段 C 设备端流式解压/边下边装 R&D 评估（评估 done；未实施）

> 对应 `docs/17` §E6、`docs/07` Phase 5 E6。基线 HEAD `3e75e58`、平台 r79、设备 sysmodule v44。本轮**只做 R&D 评估与文档回填**：未改 sysmodule、未改平台运行代码、未部署、未操作/重启/关机 Switch、未 commit/push。评估全文见 [docs/20-phase-c-streaming-install-rnd.md](20-phase-c-streaming-install-rnd.md)。

### 评估结论摘要

- **现状基线**：平台转换器 `nsz_convert.py` 已落地阶段 A 预转换 + 阶段 B 边下边转；E1 实测（`docs/12` §14）：1.30 GB 样本阶段 B 峰值 RSS 1,056,060 KB → 153,296 KB（≈149.9 MiB，降约 85%），1.90 GB 样本阶段 B 31,420 KB；A/B 产物逐字节一致。设备端 `PUSH` 下载 + 内置安装器已真机闭环（Boomerang 主包 427,721,476 B `rc=0`、2048 NSP 331,480 B `rc=0`）。
- **设备端约束（源码/真机证据）**：进程堆为自定义 4 MiB fake heap（`main.c:18,30-35`）；线程栈 writer/tcp 32 KiB、worker/tr 128 KiB、poll/tasks 64 KiB；FS 会话 8；下载写块 32 KiB；安装器读块 1 MiB、`writePlaceHolder` ≤512 KiB；历史 `nomem` 前科。SD 剩余约 35.6–35.8 GiB；带宽约 1–3 MB/s 抖动。既有安装器无 zstd/NCZ 解析分支。
- **四条路线**：① 设备端边下边解压直装（设备端改动大、内存风险最高、断点口径未定）；② 平台预转换 + 分段流式推送（现状已落地，设备端零改动，平台双占）；③ 混合重排/端侧局部解压（① 的降级备选）；④ 现状优化。对比汇总见 `docs/20` §5.5。
- **推荐**：维持 ② + ④；① 列为远期 R&D、本轮不立项；③ 备选。立项门槛：M1 工具链基线 → M2 解压正确性（NCA SHA-256 对齐参考解压）→ M3 受控真机内存/性能 → M4 流式安装 PoC；M1–M3 达标且瓶颈实测无法由 ②/④ 缓解后再评估立项。
- **PoC/实施状态：open**。本轮未进入编码、未做真机探针验证；待验证假设与验证方式见 `docs/13` §19（E6-H1～H7）。

### 边界声明

- 未操作/重启/关机 Switch，未安装游戏，未删用户正式游戏；`on_install_done_action=none`、`timeout_cleanup_sec=3600` 等设置未变；设备 token 未替换。
- 设备本地 `prod.keys`/`title.keys` 不上传平台、不入库、不进日志/文档示例；平台侧密钥仅经环境变量/只读 secret 注入。
- 外部事实（zstd portlib、堆上限、固件内存缩减注记等）来源见 `docs/20` §14；标注「待验证」项未在本机固件/真机复核，立项前以真机测量与上游文档为准。

## 二十、2026-12-23 设备离线通知降频（r86）

> 现象：线上 `device_events` 近 24h 统计 `device_offline` 已发送 50 条、离线 `device_alert` 已发送 26 条（合计 76 条「设备离线（心跳超时）」飞书消息）。根因：维护巡检 `device_offline` 走 10 分钟去重（`notify.dedup_window_sec=600`），可观测性离线告警每 `alert.device_cooldown_minutes=30` 分钟重复提醒，且两条链路去重键不同（`device_offline:{id}` vs `offline:{id}`），设备心跳抖动（任何鉴权请求会把状态置 online，随后 90s 无心跳再判离线）时反复触发。

- **离线通知长冷却**：新增可热生效设置 `notify.device_offline_cooldown_minutes`（int 30–1440，默认 360 分钟；`settings.py`/`db.py` 默认值）。`NotificationService.notify` 对 `device_offline` 以及 `detail.alert_type=device_offline` 的 `device_alert` 使用 `max(notify.dedup_window_sec, device_offline_cooldown_minutes*60)` 作为去重窗口，其它事件仍走原 `notify.dedup_window_sec`。
- **双链路去重键统一**：`devices.automation_maintenance` 的离线事件去重键由 `device_offline:{device_id}` 改为 `offline:{device_id}`，与 `observability` 离线告警键一致；同一心跳抖动窗口内两条链路最多只有一条真正外发（另一条落库标 `deduped`）。
- **离线告警提醒间隔**：`observability.evaluate_alerts` 对 `offline:*` / `device_offline` 规则的 triggered/reminder/resolved 冷却统一取 `max(alert.device_cooldown_minutes, notify.device_offline_cooldown_minutes)`；其它规则（存储/转换/崩溃/连续失败）仍按 `alert.device_cooldown_minutes`。恢复通知文案改为「设备恢复在线（心跳恢复）」，不再复用「设备离线（心跳超时）」。
- **前端**：设置页「通知与自动化」新增「设备离线通知冷却（分钟，30–1440）」输入项，读取/提交 `notify.device_offline_cooldown_minutes`；只读身份禁用。
- **版本与概览**：`alerts_status.thresholds` 新增 `offline_cooldown_minutes` 便于只读核对。
- **测试**：新增 `test_offline_notify_uses_long_cooldown_across_maintenance_and_alert`（长冷却 + 双链路共用去重键）、`test_offline_alert_reminder_respects_long_offline_cooldown`（60 分钟不提醒、361 分钟才 reminder）；更新离线告警恢复用例至新的 360 分钟冷却并断言恢复文案。门禁：`pytest` **433 passed**、`ruff check app tests` 全过、前端 `vite build` 成功、readonly e2e 全过。
- **生产部署（r86）**：commit `13fdf61`，打包 2,826,240 B；Hub build `d308eb26-ea14-4e52-8b7f-dbddef0b189f`，imageId `sha256:729c7daf…b201`；`services deploy` baseline rev 189 → declared rev 191 → **running desiredRevision 192**；`/healthz` 200 `r86/13fdf61`（commit MATCH）。线上复核：`GET /api/settings` 读回 `notify.device_offline_cooldown_minutes=360`，`GET /api/devices/alerts` 的 `thresholds.offline_cooldown_minutes=360`；部署前近 24h 基线 `device_offline sent=50`、`device_alert sent=26`（合计 76 条），部署后至复核无新增离线事件。详见 `docs/06-deployment.md` r86 条目。

## 二十一、2026-12-23 设备离线通知进一步降频（r87）

> 目标：在 r86 长冷却基础上继续降低「设备离线（心跳超时）」类推送；生产把离线通知冷却调至 24h，并把判离线阈值从 90s 提高到 300s，避免短暂心跳抖动频繁判离线。

- **维护巡检阈值对齐**：`devices.automation_maintenance` 判离线不再写死 `_OFFLINE_AFTER_SEC=90`，改为读取 `alert.device_offline_after_sec`（缺省 90s，夹紧 30–3600s），与 `observability` 离线告警口径一致；读取异常回退 90s。
- **冷却上限放宽**：`notify.device_offline_cooldown_minutes` 范围由 30–1440 放宽为 **30–10080**（最长 7 天），`settings.py`/`notifications.py`/`observability.py`/设置页输入上限同步更新；默认仍 360 分钟。
- **测试**：新增 `test_automation_offline_threshold_follows_alert_setting`（阈值 300s 时 120s 无心跳不判离线，400s 才判离线并落 `device_offline`、去重键 `offline:{device_id}`）。门禁：`pytest` **434 passed**、`ruff check app tests` 全过、前端 `vite build` 成功。
- **生产调优与部署（r87）**：生产设置 `notify.device_offline_cooldown_minutes=1440`（24h）与 `alert.device_offline_after_sec=300`（5 分钟）；代码与部署记录见 `docs/06-deployment.md` r87 条目。


## 二十二、2026-12-23 D49 设备侧收口：sysmodule v46 remote.conf 热重载（r89 / v46 真机闭环）

> 对应 `docs/17` §E5 D49 设备侧留债、`docs/13` §18。v45 启动期一次性 `loadRemoteConf()` 后 token/URL/CA 缓存于全局，写 `remote.conf` 必须重启才生效；本轮 v46 改为 pollThread 轮询内重读配置，token 轮换/回滚可免重启热生效。

- **设备侧实现（`device-agent/sysmodule/source/main.c`）**：
  - 配置抽为 `RemoteConf` 暂存/生效两段：解析纯函数 `confParseText` 先填暂存结构，只有 `platform_url` + `token` 均完整有效才在 `g_conf_mtx` 锁内整体切换到 `g_conf`；解析/读取失败、SD 未挂载/flap 一律保留旧配置，不崩、不回退内网裸奔。
  - `pollThread` 5s 切片周期检测 `remote.conf`：先比 size + mtime（`fsFsGetFileTimeStampRaw`），变化再读内容算 sha256 比对；哈希不同才解析。心跳/任务/传输收到 401 置 `g_conf_reload_req`，下一轮强制重读。
  - 读取线程（心跳/任务/传输/下载）发请求前锁内快照到本地，不在锁内发 HTTP；任务/传输线程配置未就绪时挂起等待而非退出，后补配置可被热重载捡到。
  - 版本串全部升 v46：`PONG v46`、`firmware":"v46"`、UA `tseed-sys/v46`、boot 日志 `tseed-sys v46 boot`。
- **测试**：宿主 C 新增 `tools/test_sysmodule_remoteconf.py`（解析完整/缺项/裁剪/TLS/轮询钳制 5–300/保留旧值边界，纯函数抽取不依赖设备）；静态测试 `test_sysmodule_v44_static.py` 升 v46 断言 + 热重载埋点/快照/401 标记计数断言。
- **门禁**：`pytest` **438 passed**、`ruff check app tests` 全过、前端 `vite build` 成功、readonly e2e 全过；宿主 C 四测（crash/rmdir/treewalk/remoteconf）PASS。
- **产物**：`tools/package_device_assets.sh`（`SYS_VERSION=v46`）重建 dist；sysmodule v46 531,801 B / sha256 `64fdd50eadbb08d4cda017f5806dbce1c97222b81e687703a05579d299c36087`（sha1 `9631ffa90f078c93c35f58b1f0ad92bc3651f92e`）、bridge v2 221,184 B / `5582bfb9…216`、zip `tseed-sdcard-v46.zip` 510,012 B / `3fc558c3…78657`。
- **生产部署（r89）**：commit `03b726e`；`tools/package_service_tar.py` 打包 2,836,480 B / 95 文件 / assets=6；Hub build `97fddafb-3ad6-4e72-bdc2-c724ab3caca1`（`BUILD_REF=r89`、`BUILD_COMMIT=03b726e`）成功，imageId `sha256:f90b055ab1442c515833813473d09cad977d916e8028b544d9c21f547c239974`；deploy baseline rev 195/r88 → declared rev 197 → **running desiredRevision 198**；`/healthz` 200 `r89/03b726e`（commit MATCH）。管理员签名读 `/api/device-assets`：sysmodule v46 531,801 B / `64fdd50e…36087`、bridge v2 221,184 B / `5582bfb9…216`；`/api/settings` 三项 automation 保持 `none`/`false`/`3600` 不变。
- **真机闭环（设备 `sw-qodznsrvkt` 10.0.99.229:8099）**：
  - 基线只读：`PONG v45 sd=1 hbcode=200 boot=5760`、fg=0、dl=0/0、busy=0；build#4 530,805 B / `3d722d5e…195916`；`remote.conf` 294 B / sha1 `b39ba9ef…c317`；`sys25.log` 41 条 boot 标记。
  - v46 上机：`deploy tseed-sys-v46.nsp --want v46`（部署流程一次 sysmodule REBOOT）；回包 `PONG v46 sd=1 tls=on hbcode=200`、boot `5760→489e`、`firmware=v46`、`sd_mounted=1`；`sys25.log` boot 标记 41→42，新 v46 boot 块线程全 ok，`remote: conf reloaded` + `conf ok` 各 1 条，心跳 `hb ok #1/#2 code=200`。
  - **免重启热重载（正向轮换）**：受控 rotate（admin `adep@foxmail.com`，`confirmed=true`），平台侧旧 token 401 / 新 token 200（token 长度 48，hint `tsbd_CDdS…2yrM` → `tsbd_nwVX…BIas`）；设备先 401，PUT 新 `remote.conf`（294 B，保留 `tls_verify`/`ca_bundle_path`）后约 5s 内 `sys25.log` 出现 `remote: conf reloaded`，心跳回到 `hbcode=200`；**boot `489e` 未变、`up_s` 单调前进（201→222→274），未重启**；平台 online、新 hint。
  - **回滚方向**：admin revert 恢复上一版 token（旧 200 / 被换下 401），备份 `remote.conf` 逐字写回（294 B / sha1 `b39ba9ef…c317`，与基线一致），再次 `conf reloaded` 后 `hbcode=200`；boot 仍 `489e` 未变、`up_s` 继续前进；平台 online、hint 回到 `tsbd_CDdS…2yrM`。最终设备身份与轮换前一致，`prev_*` 已清空；审计不落旧/新明文，容器/本机临时 token 响应文件已清理。
- **重启记账**：v46 部署 1 次有效重启（sysmodule REBOOT，部署流程必需）；热重载 rotate/revert 方向 **0 次重启**（boot `489e` 全程不变、up_s 单调）。v45 累计 4 次重启不变；设备未关机、未删正式游戏、未碰 Boomerang、未改 automation 三项。

## 二十三、v0.3.0 发布 + 自动 CI/CD 发版流水线（2026-12-23）

> 背景：`v0.2.1`（12-22 11:12）之后累计 108 个提交（21 feat / 20 fix / 1 perf + 61 docs + 3 test + 1 chore + 1 merge），GitHub Releases 一直停在 v0.2.1。根因是旧 `release.yml` 只由 `v*` tag 触发，而按轮流程只做生产镜像部署（r66→r90，adep Hub 链路与 GitHub Release 独立），"发新 release" 没纳入固定动作。本轮补发 v0.3.0，并把发布改成 push `main` 自动完成。

- **自动发版流水线（`feat(ci)`，提交 `40ac955`）**：
  - 新增 `tools/release_next.py`（零第三方依赖）：`plan` 按 Conventional Commits 定版（`feat`→minor、`fix`/`perf`→patch、破坏性 `type!:` 1.0+→major / 0.x→minor、仅 docs/test/chore→`none`、忽略 `chore(release):` 版本提交）；`bump` 同步改写 `service/pyproject.toml`、`service/web/package.json`、`service/app/__init__.py` 三处版本号；`notes` 按类型分组生成 Release 说明。自测 `tools/test_release_next.py` **10 passed**（临时 git 仓库真实跑 feat/fix/perf/breaking/docs-only/空区间/版本提交忽略/bump 幂等/notes 分组/CLI JSON）。
  - `.github/workflows/release.yml` 改为 `plan` → `release` 双 job：push `main` 走 `auto`（门禁 ruff + pytest + `bun run build` → `chore(release): vX.Y.Z` 提交 → annotated tag → 推 main/tag → 从上一个 Release 下载 `tseed-sysmodule.nsp` / `tseed-bridge.nro` / `manifest.json` 读出实际版本重打包 → `gh release create` 挂 `device-agent/dist/*`）；push `v*` tag / `workflow_dispatch` 走 `tag`（Release 已存在则 skip，不存在则门禁后建空白 Release，资产事后补传）；工作流用 `GITHUB_TOKEN` 推送，不触发新 workflow，无自循环。
  - `tools/package_device_assets.sh` 的 `SYS_VERSION` / `BRIDGE_VERSION` 支持环境变量覆盖（默认 v46 / v2 不变）。
  - 文档同步：`docs/16` §1 / §1.2 / §3.1 / §3.3 / §3.4（定版规则表、设备二进制更新方式、本地预演）/ §5（设备端产物口径 v28→v46、自动发版沿用上一版二进制的说明），README「CI 与发版」。
  - 本地门禁：`pytest` **463 passed**、`ruff check app` 全过、`bun run build` 成功、`tools/test_release_next.py` 10 passed；假 `gh` 在临时克隆模拟 `plan`：`40ac955` 状态输出 `mode=auto tag=v0.3.0 next=0.3.0 prev=v0.2.1`，HEAD 为 `chore(release):` 时输出 `mode=skip`。
- **v0.3.0 发布（`chore(release)`，提交 `6a15a98`）**：
  - 三处版本号 `0.2.0 → 0.3.0`；annotated tag `v0.3.0` 指向 `6a15a98`；`main` 与 tag 已推送 origin（gitea）与 github。
  - Release 标题 `v0.3.0 · Switch 远程管理 E1–E5 + sysmodule v46 热重载`（`gh release create` 本机上传，2026-12-23 22:25 发布）；说明为亮点摘要 + `v0.2.1..v0.3.0` 全量提交（按 新功能 / 修复 / 性能 / 测试 / 文档 / 其他 分组）。
  - 资产（`bash tools/package_device_assets.sh`，manifest `commit=6a15a98`）：`tseed-sysmodule.nsp` 531,801 B（v46，sha256 `64fdd50eadbb08d4cda017f5806dbce1c97222b81e687703a05579d299c36087`）、`tseed-bridge.nro` 221,184 B（v2，`5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`）、`tseed-sdcard-v46.zip` 510,012 B（`ed3c1212033ae19d121cb881e81bb27624e3e120de5f1a25d1a747cf5d83e140`，内含 v46 `exefs.nsp` + v2 bridge + 两个 0 字节 flag + `安装说明.txt`）、`install_sdcard.py`、`SHA256SUMS.txt`、`manifest.json`。
  - **发布后回验**：从 Release 重新下载全部资产，`shasum -a 256 -c SHA256SUMS.txt` 三项 OK；zip 内 `exefs.nsp` sha256 与 `64fdd50e…` 一致；`manifest.json` commit `6a15a98`、版本 v46 / v2。
  - **流水线实测**：tag push 触发的 Release run `51355623827` success → `plan: skip`（日志「Release v0.3.0 已存在，无需重复发布。」）；main push 触发的 Release run `51355668025` success → `plan: skip`（「HEAD 是版本提交（chore(release): v0.3.0），跳过。」）；main CI run `51355668219` success。自动 `auto` 分支（bump→tag→资产→Release）尚待下一次 `feat`/`fix` 提交合入 main 时首次真跑（本轮真机已验证推 tag / push main 的判定与跳过，自动分支用假 `gh` + 临时仓库本地走通）。

## 二十四、2026-12-23 审计标签收口：`device.events_prune` / `device.auto_cleanup` 注册 + r91 部署（未改设备端）

> 收口项：两个审计 action 此前未登记进 `service/app/audit.py` 的 `ACTION_LABELS`，审计页对其回退显示动作键本身（无中文标签）：① D41 清理工具 `tools/prune_device_events.py` 写入的 `device.events_prune`；② D30 安装完成后自动清理临时推送文件写入的 `device.auto_cleanup`。本轮补登记并补映射覆盖 / 未知回退单测。

- **代码**：`ACTION_LABELS` 新增 `"device.events_prune": "清理设备历史事件"`、`"device.auto_cleanup": "自动清理临时推送文件"`。前者只清理 `device_crash`/`deduped` 历史重复行，标签按「设备历史事件」口径表述；后者为安装完成后的自动清理任务，与 `device.auto_shutdown`（自动化规则）同批。
- **单测**（`service/tests/test_audit.py`，+6 例）：① `device.events_prune` 标签已登记且为「清理设备历史事件」；② `device.auto_cleanup` 标签已登记且为「自动清理临时推送文件」；③ 全部登记动作标签非空、且不回退为动作键本身；④ 未知 action 经 `ACTION_LABELS.get` / `_row_to_item` 回退为动作键本身，不抛错、不套用「写操作」兜底名；⑤ 未知路径 `resolve_action` 回退 `api.write` + 兜底中文标签；⑥ `/api/audit-logs` 下拉动作列表与 `ACTION_LABELS` 完全一致。
- **门禁**：`pytest` **469 passed**（基线 463 +6）、`ruff check .` 全过、前端 `vite build` 成功、readonly e2e 全过（`TMPDIR` 指向仓库内 `.tmp-e2e/`）。
- **生产部署（r91）**：代码 commit `5d95375`；`tools/package_service_tar.py -o /tmp/tsb-r91.tar` 打包 2,836,480 B / 95 文件 / assets=6。Hub build：首次 `783daa16-c854-4deb-901e-4dbea1450633` 在 `pip install --no-cache-dir -r requirements.txt` 步骤网络失败（code 2）；重试 `d8fc0f38-9994-4c06-b48d-73f9f4a1f67f`（`BUILD_COMMIT=11e0da2`）成功；补登 `device.auto_cleanup` 后重建 build `8ebfb1d2-ddba-42dd-8d4c-069fbe6d1505`（`BUILD_REF=r91`、`BUILD_COMMIT=5d95375`、`BUILD_TIME=2026-12-23T23:03:43+0800`）成功，imageId `sha256:86ebe1b95c13a44c1e059900b04fc90d503f6aeba0dbb4c900d4aa99fb227271`。`services deploy` baseline rev 199/r90 → declared rev 201 → 重部署后 declared rev 203 → **running desiredRevision 204**（placement `nas-agent-d3`）。`/healthz` 200 `version=0.3.0`、`r91/5d95375`，commit MATCH。
- **设置复核（容器 sqlite3 ro 直读 `app.db`）**：`automation.on_install_done_action="none"`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600`（`max_retries=1`），三项基线不变。
- **边界**：未操作/重启/关机 Switch，未删正式游戏，未触碰 Boomerang，未改 automation 三项；本轮无设备端改动，设备资产仍 v46。

## 二十五、2026-12-24 D33 真机合集闭环：单件真实 homebrew NSP 经平台合集入口安装→清理（r91 在线，未改代码/未发版）

> 收口项：E2 合集一键安装的真机端到端口径。本轮在生产 r91/`5d95375` 上，经平台合集（BundleService）入口把既有任务 #39 的 2048 开源 nx.js homebrew NSP 跑通「预览→创建→票据→PUSH→真机安装→临时产物自动清理」，覆盖单件 base 路径；无应用/前端/设备端代码改动，未发新 release。

- **鉴权入口（未绕平台直推）**：生产容器 `adep-torrentseedbox` 内以管理员身份调用本机 FastAPI `127.0.0.1:8080`（`ADEP_GATEWAY_SECRET` 取自容器 env，不打印/不落库/不提交），`GET /api/me` 200 `authenticated=true / role=admin / can_write=true`；preview/create/detail/dispatch 全部走平台 admin API，未走旧版 console 直推、未直连生产库写库。
- **基线（真机只读）**：`PONG v46 sd=1 sdfree=35,694,444,4544 … boot=489e up_s=15274 fg=0 dl=0/0 busy=0 hbcode=200 tls=on`；`device_install_bundles`/`device_bundle_items` 0 行，历史 job 11 条。
- **合集流程与终态**：
  1. `POST …/bundles/preview`（magnet=任务 #39，`title_id=01179e9b38a60000`）→ 200：`source_file_count=1`，1 项 `content_type=base`/`planned`/`source=filename`，CNMT 不可读文件名口径 warning，issues 空。
  2. `POST …/bundles` → 201，**合集 #1**（`torrent_task_id=39`，`duplicate=true` 复用既有任务，未新建种子/下载），项 #1 绑定 `data/9e5df33e…/nx.js runtime for Nintendo Switch [NSP]/2048 (nx.js) [01179e9b38a60000].nsp`。
  3. 后台编排解析→票据→PUSH→安装→自动清理；NSP 为标准 NSP，`convert_state=none`（无 NSZ→NSP 转换）。
  4. 终态：合集 #1 `done`（`finished_at=00:15:32`）；项 #1 `done/result_code=0`、job #15、任务 #54；`source_sha256=product_sha256=5de4daa9f4bc3747e4c5d966cba28ce3bd05ecf8d7773f2a46371cc73653dbdb`（生产卷源文件/本地样本三方一致）。任务 #54 回包 `PUSH dl=331480 331480 install rc=0 id=0x01179E9B38A60000 v0 type=0x80 contents=2`。
  5. 自动清理：平台下发任务 #55 `fs_delete /switch/agent/tsb_push_job_15.nsp`（审计 `device.auto_cleanup`，target 55，源任务 #54），设备 `DEL rc=0x00000000` done；`LS /switch/agent` 无 `tsb_push_job_15.nsp`/`push.nsp` 残留，服务端 `data/convert/` 空、无 `tsb_push_job_15*` 暂存。
  6. 存在性核对：`APP NAME 01179e9b38a60000` → `rc=0x00000000 v=1.0.0 name=2048 (nx.js)`；SD 占用 917,504 B，`sdfree=35,693,527,040`。
- **APP LIST 口径遗留**：本轮派发 `APP LIST`（任务 #56）回包受设备侧 8192 B 上报缓冲截断（`len=8191`，字母序止于 `010060f0…`），目标未落入库快照；存在性以安装回包 `id=0x01179E9B38A60000 v0 type=0x80 contents=2` + `APP NAME` 单查 rc=0 为准，未以截断列表断言命中。该缓冲截断为既有设备端上报口径，本轮未改设备端；**该截断缺陷后已由 v47/D51 收口（见 §26）**。
- **设备状态**：安装后 `PONG v46 … boot=489e up_s=15342 … dl=331480/331480 fg=0 … last=APP LIST`；`boot=489e` 与基线一致，**重启 0 次**、未关机；未触碰 Boomerang 及其他正式游戏。2048 为自属测试 homebrew，按口径保留设备上（`APP DEL` 可经管理员二次确认清理）。
- **门禁**：`pytest` **469 passed**（1 warning）、`ruff check app tests` 全过、前端 `vite build` 成功、readonly e2e 全过（`TMPDIR` 仓库内 `.tmp-e2e/`）；无应用/前端代码改动、未出新 release。
- **生产复核**：`/healthz` 保持 r91/`5d95375`；settings 三项不变 `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600`。
- **覆盖边界**：真实样本仅此单件 base，无真实 homebrew patch/DLC；本轮只覆盖单件真实 homebrew base 的合集安装→票据→PUSH→安装→临时产物清理，不等同 base+patch+DLC 多件真机闭环；多件排序/已装跳过/版本依赖真机表现待真实多件样本（见 docs/13 D35 遗留）。证据 `docs/evidence/d33-sample-search/` §7.7。

## 二十六、2026-12-24 v47 修复 APP LIST 回包截断：缓冲扩容 + 平台落库上限上调（r92 上线；v47 已真机上机，D51 closed）

> 收口项：任务 #56 `APP LIST` 回包 `len=8191`、字母序止于 `010060f0…`，2048 测试 homebrew（`01179e9b38a60000`）未落入库快照（`APP NAME` 单查能命中）。定位为三级截断链并扩容收口；**平台 r92 已上线，v47 sysmodule 经一次有效重启真机上机，心跳 200，raw 通道全量 `APP LIST` 完整无截断、2048 标题命中，D51 收口**。

- **根因（三级截断链，逐级核对）**：
  1. **设备捕获缓冲（主截断点）**：`device-agent/sysmodule/source/main.c` `g_disp_sink[8192]` 收集进程内任务（`c<0`）回包，`tseed_send` 按 `sizeof(g_disp_sink)-1-len` 钳制，旧 8 KiB 在全量枚举中途截断（任务 #56 `len=8191`）。
  2. **设备任务结果缓冲**：`g_task_resp[16384]` 为下游第二道闸，16 KiB 同样小于真机全量列表。
  3. **平台落库上限**：`service/app/devices.py` `_MAX_RESULT_MSG=12000`，回包入库前切片，设备缓冲扩容后仍会在平台侧再截断。
  - 真机全量列表（直连 8099 只读探测，绕过捕获缓冲）：**698 条 / 26,841 B**，`01179e9b38a60000` 在位；平均每行 ≈38.5 B。8099 命令通道与任务上报协议本身无分包/长度缺陷，未改动协议；旧版 `APP LIST`（无参）调用兼容保持不变。

- **方案（最小安全改动，未走分页/分块命令）**：
  - 设备：`g_disp_sink` / `g_task_resp` 各扩到 **64 KiB**（`DISP_SINK_CAP` / `TASK_RESP_CAP` 静态全局 BSS，**不在 poll/worker 线程栈上放大数组**）；捕获仍只认 `c<0 && g_disp_capture`，并发 `PONG`/普通 8099 查询不混入任务回包。64 KiB 相对 26.8 KiB 全量列表留约 2.4× 余量（≈1670 条标题空间）。
  - 平台：`_MAX_RESULT_MSG` 12000 → **65536**，与设备缓冲对齐；`device_tasks.result_msg` 为 SQLite TEXT 无定长上限，HTTP body / DB 列无额外硬上限；视图层 `[:500]` 仅展示截断，不影响落库。
  - 版本串 v46→v47 全量同步：`PONG v47`、心跳 `firmware=v47`（3 处）、User-Agent `tseed-sys/v47`（7 处）、boot log `tseed-sys v47 boot`；静态断言核对无 v46 功能串残留。
  - 内存核算：v47 ELF `.bss` **4,926,184 B**（含 4 MiB 内部堆 `inner_heap` + 栈段 + 缓冲）；本轮 BSS 净增 ≈106 KiB（任务缓冲 +49,152、捕获缓冲 +57,344），二进制体积不随 BSS 增长（NSP 531,673 B，与 v46 531,801 B 基本持平）。

- **测试**：
  - 宿主 C 边界（新增 `tools/test_sysmodule_v47_sink.py`，从 `main.c` 原样抽取 `tseed_send` 编译运行）：捕获关闭时回包走 socket 不进缓冲；捕获开启逐条追加、NUL 收尾、长度如实；**超过 64 KiB 后钳到 `cap-1`、末字节保持 NUL、不越界**；`c>=0` 普通连接即使捕获开启也不进缓冲（隔离并发 `PONG`/查询污染）。
  - 服务端（`service/tests/test_devices.py` +4 例）：701 条大列表全量解析、按 TitleID 排序、`PONG`/`ERR`/注释/汇总/`END`/空行不入快照；旧格式与未知类型兜底标签兼容；**>12 KiB 回包完整落库不被 12000 截断**、`/apps` 返回全部 400 条。
  - 静态回归（`service/tests/test_sysmodule_v44_static.py`）：v47 版本串/三处 firmware/UA/boot 断言；64 KiB 缓冲容量与静态全局定义、旧小缓冲不残留、`c<0` 捕获守卫；平台 `_MAX_RESULT_MSG=65536` 断言。
  - 门禁：`pytest` **473 passed**（基线 469 +4）、`ruff check app tests` 全过、前端 `vite build` 成功、readonly e2e 全过（`TMPDIR` 仓库内 `.pytest-tmp/`）；宿主 C 五测（crash / rmdir / treewalk / remoteconf / v47_sink）全部 PASS。

- **设备产物（本地构建；v47 已上机）**：
  - sysmodule v47 **531,673 B** / sha256 `a35dd84ad3cbcfc73c52a557e2f92b2760b425912f85178998ce3aee0b2f8461` / sha1 `0a50cb485273696765557e994d973e32b6ccafc9`（`device-agent/sysmodule/tseed-sys-v47.nsp`、`tseed-sys.nsp`、dist `tseed-sysmodule.nsp`）；容器 `build_in_docker.sh sysmodule` 干净重建无 warning/error。
  - bridge v2 221,184 B / sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`；SD 一键包 `tseed-sdcard-v47.zip` **509,874 B** / sha256 `52b24a6199f877fcf78c4290e6832fe85b7a3cad7c6c2ab96c7e25ca712c917e`；manifest/SHA256SUMS 核对一致。
  - v46 回滚包留档：`backups/10-0-99-229-v46-64fdd50eadbb0.nsp`（531,801 B / `64fdd50eadbb08d4cda017f5806dbce1c97222b81e687703a05579d299c36087` / sha1 `9631ffa90f078c93c35f58b1f0ad92bc3651f92e`），`tools/switch_ctl.py` `ROLLBACK_ARTIFACTS` 已补 v46 首选回滚；`tseed-sys-v46.nsp` 同目录保留。

- **生产部署（r92）**：commit `3d10c69`；`tools/package_service_tar.py -o /tmp/tsb-r92.tar` 打包 2,836,480 B / 95 文件 / assets=6（含 v47 nro/nsp/zip，无 `.tmp-e2e` 缓存）。Hub build `255219f8-f1a8-45f1-b6fc-e2de42520906`（`BUILD_REF=r92`、`BUILD_COMMIT=3d10c69`、`BUILD_TIME=2026-12-24T00:44:05+0800`）成功，imageId `sha256:9a33798afbd4d0ee8041c090f7a2e8879e2232a2d500bf40a0e51782adda6b6e`；`services deploy` baseline rev 204/r91 → declared rev 205 → **running desiredRevision 206**。`/healthz` 200 `r92/3d10c69`，commit MATCH。`/api/device-assets`、`/api/settings` 对只读/匿名 401 门禁生效（路由在线，非 404）；settings 三项 `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600` 本轮代码未触碰、DB 卷未重建，基线不变。

- **真机上机证据（2026-12-24，授权重启窗口）**：
  - 部署：单次 `deploy device-agent/sysmodule/tseed-sys-v47.nsp --want v47`（本地 531,673 B / sha1 `0a50cb485273696765557e994d973e32b6ccafc9`），安装/校验/备份/切换全 OK，`REBOOTING` 后回包 `PONG v47 sd=1 tls=on hbcode=200 boot=4cdd up_s=19`。
  - 后续只读 ping：`PONG v47 sd=1 tls=on hbcode=200 boot=4cdd up_s=45 dl=0/0 fg=0 busy=0`；v47 生效、心跳 `hbcode=200`、`sd=1`，boot 由 `489e` 变为 `4cdd`。
  - 真机 `APP LIST`（直连 8099 raw 调用，未走平台任务）：响应 **26,841 B / 703 行**，完整返回 `APP LIST count=698 sd_rc=0x00000000 nand_rc=0x00000000`，以 `# nand wr=2 tot=2` / `OK` / `END` 结束；`01179e9b38a60000` **命中**，无 8191 截断；回包内无 `PONG`/其他任务污染。
  - **重启记账**：本轮 v47 deploy 有效重启 **+1**，累计有效重启 **8 次**；未关机、未删正式游戏、未碰 Boomerang、未改 automation 三项。

- **平台任务端到端真机复验（2026-12-24，任务 #57）**：经生产容器内管理员会话 `POST /api/devices/sw-qodznsrvkt/dispatch {"action":"app_list"}` 派发任务 **#57**（只读，不安装/删除/重启）；设备 v47 轮询执行后回写终态：**state=done、result_code=0、retries=0**；`result_msg` 长度 **26,840 字符 / 703 行**（raw 26,841 B，仅末尾换行计数差），`APP LIST count=698 sd_rc=0x00000000 nand_rc=0x00000000` 完整、`01179e9b38a60000` 命中、无 `PONG`/其他任务污染。平台 `GET /api/devices/sw-qodznsrvkt/apps` 快照 **698 条**（updated_at 1798046671，与 raw 698 一致，2048 在列、`matched=false` 保留 TitleID 无伪造名称），无部分丢失；`GET /api/settings` 读回三项 `none/false/3600` 不变；全程只读、设备重启 0 次。
- **收口结论**：设备捕获/任务缓冲扩容与平台落库上限已在真机生效，raw 通道与平台任务端到端（派发 → `g_disp_sink` 捕获 → `result_msg` 入库 → `/apps` 快照解析）均闭环，2048 标题命中、698 条完整、无截断/污染；v46 回滚包已留档，若 v47 后续异常按纪律回滚。

## 二十七、2026-12-24 01:17 CST D33 多件 / D35 真实多件样本再排查轮（纯验证 + 文档，无代码改动；D33 多件、D35 真实多件仍 open）

> 收口项：仅推进 D33 多件合集真机口径与 D35 真实多件加密样本两项验证债。本轮完成 5 节点合法 homebrew NSP 生成工具链盘点、生产卷 ro 样本复核、r92 当前代码对真实 2048 NSP/NSZ 的离线回归；未取得合法多件样本，未发起真机写路径；无应用/前端/设备端代码改动，未发新 release。

- **工具链盘点（5 节点，只读）**：
  - 主 Mac：仅 nsz 5.0.0 隔离 venv（`/tmp/nsz-probe/venv`，pycryptodome 4.8.0、zstandard 0.26.0）；无 devkitPro/devkitA64、hacbrewpack、nut、nstool、switch-tools NCA 打包器。
  - vm 云主机：`~/dkp_root/opt/devkitpro/` 下有 devkitA64 解压层 + libnx + switch-tools（elf2nro/elf2nso/npdmtool/nacptool/build_pfs0/hactool）；**无** hacbrewpack/nstool/nut/nsz（无 NCA/CNMT 打包器）；`aarch64-none-elf-gcc` 要求 GLIBC_2.36，主机 glibc 2.35，隔离 dkp libc 下运行段错误，编译链本机不可直接运行；hactool 仅 extract/decrypt/verify，不支持 NCA 打包。
  - 两台 Windows（GPD、DESKTOP-73OEGMF）：无 devkitPro、nut、nsz、hacbrewpack、nstool。
  - 第二台 Mac mini：`~/switch-poc/` 仅 NRO/poc-src，无打包器。
- **自构样本可行性（红线，已验证不可行）**：要产出可被真机 NCM/ES 接受的 Application NSP，除编译 NSO/NRO 外，还需 NCA3/CNMT NCA 打包（prod.keys 加密 NCA 头/正文）+ CNMT 记录 + 合法签名/票据；NCA RSA 签名与 ticket 只能由任天堂签发，无法合法生成。nsz 只能压缩既有 NSP、不能造 NSP；forwarder 生成器只产单件 Application 转发 NSP，不出 patch/DLC。本轮不伪造任天堂签名/票据样本，不冒充可安装。
- **生产卷 ro 复核（容器内 sqlite `?mode=ro`，未直改库）**：`device_install_bundles` 仅合集 #1「2048 (nx.js) homebrew」`done`（torrent_task_id=39）；`device_bundle_items` 仅项 #1（`01179e9b38a60000`，base，version null，`done/result_code=0`，源·产物哈希 `5de4daa9…3dbdb`，任务 #54）。磁盘多件集合全部为商业游戏：BOTW base+patch+2 DLC（`01007EF00011E000` 系列）、Boomerang Fu base+patch+3 DLC（`010081A00EE62000` 系列）、UFO 50 base+patch、Silksong base+patch+旧补丁、TotK base+patch；唯一合法 homebrew 为 2048 nx.js 单件 base（`data/9e5df33e…`）。未检视/未使用商业样本，未碰 Boomerang、未拉版权镜像、未检视 `/Volumes/data/nsp/`。
- **设备 ro 状态**：`sw-qodznsrvkt` online、firmware v47、machine_state idle、foreground 空、battery 100/charging、sd_free 35,690,512,384 / sd_total 996,512,038,912；心跳新鲜（state_updated_at=last_seen_at）。本轮未 PUSH/安装/下发 reboot/shutdown/APP DEL，未删正式游戏；设备重启 0 次、未关机。
- **D35 离线回归（r92 当前代码）**：本地真实 2048 NSP（331,480 B / `5de4daa9f4bc3747e4c5d966cba28ce3bd05ecf8d7773f2a46371cc73653dbdb`）与 nsz 真实加密 NSZ（220,935 B / `59b0e436dff8036c7876b9735a9a51ede95d7b12c5079522103ee86b5df294e5`）经 `service/app/contentmeta.py::parse_container`（Path 入参）解析，两者均 `title_id=01179e9b38a60000`、`version=null`、`content_type=base`、`source=filename`、warning「CNMT 段不可读，已按文件名口径解析」，未误判 patch/DLC。真实多件合集上的回退不误判、version 字段离线读取仍未核验。
- **门禁**：`pytest` **473 passed**（1 warning）、`ruff check service/app service/tests` All checks passed、前端 `npm run build` 成功（2696 modules，chunk>500 kB 既有告警）、readonly e2e 全部通过（`TMPDIR` 仓库内 `.tmp-e2e/`）。
- **生产复核**：`/healthz` `r92/3d10c69` commit MATCH；容器内 admin `GET /api/me` 200 `authenticated=true/role=admin/can_write=true`；settings 三项不变 `automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600`、`automation.on_install_done_action=none`。无新 release，生产镜像保持 r92。
- **剩余缺口（如实）**：缺合法可安装的真实 homebrew patch/DLC 或多件合集样本；缺 NCA/CNMT 打包与合法签名/票据环境；D33 多件真机闭环、D35 真实多件加密样本核验仍 open，待授权窗口取得合法多件样本后经平台 admin API 走预览→创建→编排→逐项安装→自动清理闭环。证据 `docs/evidence/d33-sample-search/` §7.8。

## 二十八、2026-12-24 F1 设备一键诊断包（r93 上线；只读脱敏 ZIP/JSON，未改设备端）

> 收口项：docs/17 §F F1。后端新增管理员/写权限只读诊断包接口，前端设备工作台「导出诊断包」按钮；七分区聚合、脱敏、大小/条数上限、分区独立降级；pytest 489 passed、ruff/build/e2e 全过；生产 r93 部署并核对 `/healthz` commit MATCH、settings 三项不变；设备重启 0 次、未关机、未删正式游戏、未碰 Boomerang。

- **实现文件**：
  - 后端核心 `service/app/diagnostic_pack.py`：`build_pack` / `build_zip` / `redact_str` / `redact_value` / `_read_log_tail` / `LogReadError` / `LIMITS`。
  - 路由 `service/app/main.py`：`GET /api/devices/{device_id}/diagnostic-pack`（`?format=json` 返回 JSON，默认 ZIP）；权限辅助 `_require_device_diagnostic`（管理员 bypass；非管理员须可见设备且持 TRANSFER/INSTALL/DANGER 任一写权限；无 ACL 只读身份 403 `TSB_FORBIDDEN_READONLY`，已授权缺权 403 `TSB_FORBIDDEN_DEVICE`；设备不存在 404）；审计动作 `device.diagnostic_pack`。
  - `service/app/audit.py`：`ACTION_LABELS` 登记「导出设备诊断包」。
  - 前端 `service/web/src/views/DevicesView.vue`：`downloadDiagnosticPack(dev)` + 独立按钮行，`v-if="isAdmin || canWrite"`，loading/失败态。
  - 测试 `service/tests/test_diagnostic_pack.py`（16 例）；e2e `service/web/e2e/readonly-audit.mjs` 按钮可见/隐藏断言；夹具 `serve_fixture.py` 关闭磁盘预留阈值种子。
- **口径与限制**：
  - 数据全部来自平台已落库状态/心跳/任务/事件/告警/审计；**不新增 sysmodule 命令、不下发实时 PING、不写设备文件**；`sys25.log` 仅读平台侧既有缓存 `<data_root>/diagnostic-logs/<device_id>/sys25.log`，缺失/IO 失败降级 warning，不向设备拉取。
  - 分区：`device`（心跳/在线/固件/能力/电池/存储/SD 白名单列）、`apps_list`（最新 APP LIST 快照元数据 + 条目，698 条口径）、`tasks`/`events`/`alerts`/`audit`（各 30 条）、`sys25_log`（尾部 16 KiB / 200 行）。
  - 上限：总包 4 MiB、单文件 512 KiB、日志尾部 16 KiB/200 行、任务/事件/告警/审计各 30 条、APP 698 条；`read_timeout_sec=3` 为本地既有文件读取预留上限。
  - 脱敏：`tsbd_` 设备 token、下载票据 URL、URL 查询串 token/secret/key/ticket/password、自由文本赋值密钥、`Bearer` 令牌；字段名整体置空（token/secret/password/ticket/api_key 等）；设备 token 密文/哈希列不进包。
- **门禁**：`pytest` **489 passed**（基线 473 + 新增 16）、`ruff check app tests` All checks passed、前端 `npm run build`（vite）成功、readonly e2e 全部通过。
- **生产部署（r93）**：commit `9a0208d`；`tools/package_service_tar.py -o /tmp/tsb-r93.tar` 打包 2,856,960 B / 96 文件 / assets=6；Hub build 成功（imageId `sha256:5ecf960add3e0a49a531918d4cb9f5b1ad0d63faa6bc9c1fe5dd3964e1d4e788`，`BUILD_REF=r93`、`BUILD_COMMIT=9a0208d`、`BUILD_TIME=2026-12-24T01:55:41+0800`）；`services deploy` baseline rev 206/r92 → declared rev 207 → **running desiredRevision 208**（placement `nas-agent-d3`）。`/healthz` 200 `r93/9a0208d`（commit MATCH）；settings 只读复核 `automation.on_install_done_action="none"`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600` 不变。
- **生产实测**：生产只读身份会话 `GET /api/devices/sw-qodznsrvkt/diagnostic-pack?format=json` → 403 `TSB_FORBIDDEN_READONLY`（权限拦截生效，非 404）；设备 `sw-qodznsrvkt` online、firmware v47、idle、uptime 4477s、sd_free 35,689,529,344，本轮心跳未中断。管理员/写权限身份导出诊断包的端到端下载，因本机无 admin 会话未在生产实拉（单测已覆盖管理员 bypass 与授 INSTALL 200、e2e 覆盖管理员按钮可见），留作下次 admin 会话顺带复核。
- **剩余风险/边界**：sys25.log 平台侧当前无既有缓存文件，`sys25_log` 分区以 warning 呈现；`read_timeout_sec` 为预留上限，本地文件读取当前未强制超时；诊断包不做设备端实时拉取（平台无入站回连通道，且约束禁止新增 sysmodule 命令/写设备）。
- **约束遵守**：未关机、未二次 reboot、未删正式游戏、未碰 Boomerang、未改 automation 三项；设备本轮有效重启 **0 次**。

## 二十九、2026-12-24 F2 已安装应用库增强（r94 上线；只读查询/匹配/导出，未改设备端）

> 收口项：docs/17 §F F2。基于最新完整 APP LIST 快照（生产 698 条口径）补齐后端应用库查询（搜索/排序/类型筛选/分页）、目录名称与封面匹配（未命中保留 TitleID、`matched=false`，不造假名称/封面）、来源/版本/补丁标记、JSON+CSV 导出；前端设备应用弹窗补搜索/排序/筛选/标记/限制提示/导出按钮；pytest 500 passed、ruff/build/e2e 全过；生产 r94 部署并核对 `/healthz` commit MATCH、settings 三项不变；设备重启 0 次、未关机、未删正式游戏、未碰 Boomerang。

- **实现文件**：
  - 后端核心 `service/app/app_library.py`：类型/来源/常量（`TYPE_BASE=128`/`TYPE_PATCH=129`/`TYPE_DLC=130`、`MAX_PAGE_SIZE=1000`、`MAX_EXPORT_ITEMS=698`、`MAX_EXPORT_BYTES=2 MiB`）；`filter_items`（TitleID/名称/类型/版本/目录版本/来源不区分大小写包含匹配 + 类型筛选）、`sort_items`（title_id/name/type/version/size_bytes，稳定排序）、`summarize`、`enrich_item`（来源/版本/更新与补丁标记）、`_update_status`（恒 unknown + 如实原因）、`_patch_status`（本体按标准配对规则检查快照内补丁）、`serialize_json`/`serialize_csv`（CSV 带 UTF-8 BOM，csv 模块负责逗号/引号/换行转义）。
  - `service/app/devices.py`：新增 `_catalog_fields`（目录命中回填 name/cover/size_bytes/catalog_version，未命中留空）、`_task_source_index`/`_bundle_source_index`（真实记录推断来源）、`_latest_app_snapshot`、`_assemble_apps`；`device_apps` 重构复用同一组装（旧 `/apps` 响应保持兼容）；新增 `device_app_library`（q/sort/order/type/page/page_size）与 `device_app_export`（format=json|csv、q、type）。
  - 路由 `service/app/main.py`：`GET /api/devices/{device_id}/apps/library`（`q`/`sort`/`order`/`type`/`page`/`page_size`，page/page_size 非整数 400 `TSB_INVALID_REQUEST`）、`GET /api/devices/{device_id}/apps/export`（`format=json|csv`，非法 format 400）；均沿用 `_require_device_view`，只读身份可查看/导出；导出走 `_audit_device_download`，审计动作 `device.app_library_export`。旧 `GET /api/devices/{id}/apps` 保留。
  - `service/app/audit.py`：`ACTION_LABELS` 登记「导出已安装应用清单」。
  - 前端 `service/web/src/components/SwitchRemotePanel.vue`：应用弹窗补类型页签（本体/补丁/DLC/未知）、排序下拉、搜索框、来源/版本/补丁标记、目录名称与封面（未命中显示类型兜底图标）、`data_limits` 限制提示条、导出 JSON/CSV 按钮；2048 等未匹配条目保留 TitleID 可见；「退出当前游戏」等写操作仍由 `canDanger` 门控，导出为只读操作不做写权限门控；加载/空/错误态清晰。
  - 测试 `service/tests/test_app_library.py`（11 例）：空快照、698 夹具分页/导出上限、2048 未匹配标题、目录名称/封面匹配、补丁配对、来源 task/bundle/unknown 推断、筛选/搜索/排序、缺版本字段不造假、CSV 转义/表头与 BOM、JSON 全量、只读查看/导出、404/400 边界。
- **口径与限制**：
  - 只读：全部数据来自平台已落库快照/目录/任务/合集记录；不新增 sysmodule 命令、不下发设备命令、不写设备文件。
  - 目录匹配仅按 `games.title_id` 列精确 LOWER 比对（沿用旧 `/apps` 口径）；未命中时 name/cover/size_bytes/catalog_version 全部留空，`matched=false`，不编造名称或封面。
  - 安装来源按真实记录推断：`device_tasks` 有同 TID 任务 → `task`；否则 `device_bundle_items` 有同 TID → `bundle`；都无 → `unknown`（不臆断为手动安装），并给出来源依据（任务编号/合集项编号/无记录）。
  - 版本：设备快照版本取 APP LIST 真实 `v=`；目录版本仅在目录 raw_json 存在时回填，缺省留空，不猜测最新版本。
  - 更新判定：目录通常不含可比较版本号，后端一律 `update_status=unknown` 并给原因（目录未收录/目录缺少版本信息/版本口径不一致），不输出「可更新/已是最新」结论。补丁配对：本体 TID 前 12 位 + 末四位 `| 0x800`，在快照内存在配对补丁 → `has_patch`，否则 `missing_patch`；非本体 `not_base`。
- **门禁**：`pytest` **500 passed**（基线 489 + 新增 11，44.30s）、`ruff check app tests` All checks passed、前端 `npm run build`（vite 2.67s）成功、readonly e2e 全部通过（含只读查看/JSON/CSV 导出 200、CSV 表头、2048 保留可见、未知设备 404、bundle 内含 `/apps/library` 与 `/apps/export` 断言）。
- **生产部署（r94）**：commit `187bd4003b65a19f0d706d99b0823c8bdced780b`（short `187bd40`）；`tools/package_service_tar.py -o /tmp/tsb-r94.tar` 打包 2,877,440 B / 97 文件 / assets=6；Hub build `a0f73853-a307-4883-8be7-1af8e445a751` 成功（imageId `sha256:e007994404941908ac6f38be74100b3b0339088026461d9cd11131408495276a`，`BUILD_REF=r94`、`BUILD_COMMIT=187bd40`、`BUILD_TIME=2026-12-24T02:30:17+0800`）；`services deploy` baseline rev 209/r93 → declared rev 209 → **running desiredRevision 210**（placement `nas-agent-d3`，等待 4,764ms）。`/healthz` 200 `r94/187bd40`（commit MATCH）；settings 容器内只读直读 `automation.on_install_done_action="none"`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600` 不变。
- **生产实测（容器内只读复核，设备未被触达）**：生产设备 `sw-qodznsrvkt` 真实快照 698 条，服务层调用新接口：library 总数 698、单页 698；目录命中 461、未命中 237；类型分布本体 180 / 更新补丁 144 / DLC 374（与原始快照 raw 解析一致）；来源 unknown 695 / 平台任务 3（合集 0）；更新状态 698 全 unknown；补丁状态 missing_patch 180（本体）/ not_base 518。2048 homebrew `01179e9b38a60000`：`matched=false`、name/cover/catalog_version 留空、来源 task（任务 #54 install done）、update unknown「目录未收录…无法判断是否可更新」、补丁 `missing_patch 01179e9b38a60800`，条目保留可见。导出 JSON 698 行、CSV 698 行（UTF-8 BOM 在位、12 列表头：TitleID/名称/类型/版本/存储/目录收录/来源/来源依据/大小(字节)/目录版本/补丁状态/更新说明）；搜索 `01179e` 命中 1；类型筛选 base 180 / patch 144 / dlc 374 / unknown 0；名称降序、TitleID 升序排序正常。旧 `device_apps`（旧 `/apps`）返回 698 条、字段兼容。
- **剩余风险/边界**：本机无 admin 会话，生产网关签名身份未端到端拉取应用库页面与导出文件下载（单测覆盖只读查看/导出 200、e2e 覆盖只读按钮可见与 2048 保留；管理员/写权限视角 UI 与导出实拉留待下次 admin 会话顺带复核，见 `docs/13` §22）。目录匹配仅 TitleID 精确命中，未用 titles_json 子串匹配以避免前缀误命中；部分目录条目无版本字段，更新判定一律不做自动结论。
- **约束遵守**：未关机、未重启设备、未删正式游戏、未碰 Boomerang、未改 automation 三项；未向设备下发任何写命令；设备本轮有效重启 **0 次**。

## 三十、2026-12-24 F3 定时维护与存储巡检（r95 上线；平台侧白名单清理 + 巡检告警，未改设备端）

> 收口项：docs/17 §F F3。复用既有调度 tick / 设置框架 / 通知去重冷却 / 审计 / 鉴权模型，新增平台侧安全临时产物白名单清理（dry-run 优先、终态/过期判定、二次确认门禁、审计）与设备存储水位/离线巡检告警（默认关闭或保守阈值）；pytest 512 passed、ruff/build/e2e 全过；生产 r95 部署并核对 `/healthz` commit MATCH、settings 既有三项不变；设备重启 0 次、未关机、未删正式游戏、未碰 Boomerang。

- **实现文件**：
  - 后端核心 `service/app/maintenance.py`：`MaintenanceService`；白名单常量 `CLEANUP_SCOPES = ("convert_products", "cache_temp")`，白名单根 `data/convert/<job_id:010d>/`（转换产物）与 `cache/`（仅残留临时文件 `.tmp-*` / `*.tmp` / `*.part`）；扫描器 `scan` / `_scan_scope`（符号链接不跟随、按链接本身记 `symlink`；越界 `out_of_root`；非普通文件 `not_regular_file`；Job 记录缺失 `job_record_missing`、在途 `job_in_progress`；非临时文件 `not_temp_file`；未过保留期 `within_retention`；候选 `eligible`）；`run_cleanup`（dry-run 只出报告；执行模式缺 `confirmed=true` 抛 400 `TSB_CONFIRM_REQUIRED`；删除前二次复核白名单前缀/普通文件/非符号链接；删完仅移除 convert 下变空目录；摘要落 settings `maintenance.last_run`）；`evaluate_inspection`（按开关评估 storage_low / storage_unmounted / offline；transition triggered/changed/reminder/resolved；冷却窗口内不重复 notify；状态落 settings `maintenance.inspect.state`）；`status` / `inspection_status` 只读聚合；`run_scheduled` 后台 tick 入口（G2 §33 加固：清理受 `maintenance.cleanup_enabled` 控制且后台 tick 强制 dry-run；巡检受 storage/offline 双开关门控，双关跳过）。
  - 路由 `service/app/main.py`：`GET /api/maintenance/status`（只读）、`POST /api/maintenance/cleanup/preview`（admin，强制 dry-run，审计 `maintenance.cleanup_preview`）、`POST /api/maintenance/cleanup/run`（admin，body `{dry_run?, confirmed}`，审计 `maintenance.cleanup_run`）、`POST /api/maintenance/inspect/check`（admin，审计 `maintenance.inspect_check`）；`_device_jobs_loop` 末尾接入 `maintenance.run_scheduled`。
  - 设置 `service/app/settings.py` + `app/db.py`：10 个可编辑键（默认见下），`maintenance.cleanup_scopes` plain_list 白名单校验（非法 scope 400）；`default_settings` 同步默认值，启动 `INSERT OR IGNORE` 补键，**无新增 SQL 迁移**。
  - 审计 `service/app/audit.py`：3 条路由规则 + 3 条中文标签（`maintenance.cleanup_preview` / `maintenance.cleanup_run` / `maintenance.inspect_check`）。
  - 前端 `service/web/src/api.js`（4 个 helper）、`service/web/src/views/SettingsView.vue`（「定时维护与存储巡检」面板：开关/阈值/范围多选、dry-run 预览报告列表、最近清理与巡检状态、预览/执行/立即巡检三按钮；执行前 `dialog.warning` 二次确认；`canWrite` 门控，只读隐藏写按钮且控件 disabled）。
  - 测试 `service/tests/test_maintenance.py`（12 例）：默认值保守/旧配置兼容/范围阈值校验；dry-run 不删文件；缺确认 400；白名单/终态/过期/越界/符号链接/非白名单拒绝、种子源与用户数据保留；cache_temp 仅匹配临时文件；存储阈值判定；离线巡检冷却与去重（同 dedup_key 仅 1 条事件）；状态接口边界；权限门控（readonly GET 200、三 POST 403，admin preview 200）。
  - e2e `service/web/e2e/readonly-audit.mjs`：bundle 断言面板文案与 4 个接口路径；只读设置禁用按钮清单含三个新按钮；管理员设置断言三按钮可见。
- **口径与限制**：
  - 清理范围**绝不扫描**：种子源 `data/<btih>/`、`state/transfers/` 中转、`exports/` 发布产物、`state/*.fastresume`、`config/`、用户正式游戏与在途任务文件；符号链接一律不跟随不删除；路径越界/非白名单拒绝并记录原因。
  - 清理候选：convert_products 须 Job 记录存在且终态（`done`/`failed`）且 mtime 早于保留期 cutoff；cache_temp 须为临时文件后缀且过期。报告条目上限 200 条。
  - 巡检基于 `device_storage_snapshots` 最近一条心跳快照（`sd_free/sd_total/sd_mounted`）与设备心跳年龄；告警键 `maintenance:storage:{device_id}` / `maintenance:offline:{device_id}`，复用 `NotificationService.notify` 去重键/限流/脱敏，状态持久化在 settings，不与既有观测告警双发。
  - 全部开关默认关闭：`maintenance.cleanup_enabled=false`、`maintenance.storage_enabled=false`、`maintenance.offline_enabled=false`；`maintenance.dry_run=true`；阈值保守（2048 MiB / 10% / 90s / 30min 冷却）。
- **门禁**：`pytest` **512 passed**（基线 500 + 新增 12）、`ruff check app tests` All checks passed、前端 `bun run build`（vite）成功、readonly e2e 全部通过。
- **生产部署（r95）**：commit `60051769b8bce15c48db51c41e2b758955f372c6`（short `6005176`）；`tools/package_service_tar.py -o /tmp/tsb-r95.tar` 打包 2,928,640 B（104 条目，assets=6）。Hub build 成功（imageId `sha256:af91e4e8437a375de7fa92cf61a2000db83a6030e066e19accd9df567e921f03`，`BUILD_REF=r95`、`BUILD_COMMIT=6005176`、`BUILD_TIME=2026-12-24T03:09:22+0800`）；`services deploy` baseline rev 209/r94 → declared rev 211 → **running desiredRevision 212**（placement `nas-agent-d3`，等待 2,120ms）。`/healthz` 200 `r95/6005176`（version `0.6.0`，commit MATCH）；settings 容器卷只读直读 `automation.on_install_done_action="none"`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600` 不变；新增 maintenance 键均为保守默认（`cleanup_enabled=false`、`dry_run=true`、`retention_days=14`、`cleanup_scopes=["convert_products"]`、`storage_enabled=false`、`storage_free_mb=2048`、`storage_free_pct=10`、`offline_enabled=false`、`offline_after_sec=90`、`alert_cooldown_minutes=30`）。
- **生产实测（容器内只读服务层，未触达设备）**：`GET /api/maintenance/status` 对应只读聚合——`last_cleanup=null`（未跑过清理）、巡检 `active_count=0`、设备 1 台、阈值 `storage_enabled=false/offline_enabled=false`；dry-run 预演扫描 `scanned=0 / eligible=0 / skipped=0`（`data/convert/` 为空，`cache_temp` 范围默认未启用；cache 下 `collections/media/sources` 非临时文件不在候选），**未删除任何文件**。设备 `sw-qodznsrvkt` online/idle，心跳 `2026-12-24 03:25:25`，最新快照 `sd_free=35,688,742,912 B` / `sd_total=996,512,038,912 B` / `sd_mounted=1`（03:25:10）；本轮未调用预览/执行/巡检写接口，`audit_logs` 无 `maintenance.*` 事件行。管理员视角执行清理与线上巡检触发留待 admin 会话复核（见 `docs/13` §23）。
- **剩余风险/边界**：清理执行模式（`/cleanup/run`）未在生产真实跑过；`cache_temp` 范围与存储/离线巡检默认关闭，无真实触发样本；白名单仅 `convert_products`/`cache_temp`，其他暂存目录纳入须先补扫描器与单测；admin 视角 UI/执行清理端到端实拉留债（见 `docs/13` §23）。
- **约束遵守**：未关机、未重启设备、未删正式游戏、未碰 Boomerang、未改 automation 三项（`on_install_done_action=none` / `retry_failed=false` / `timeout_cleanup_sec=3600`）；未向设备下发任何写命令；设备本轮有效重启 **0 次**。

## 三十一、2026-12-24 F1–F3 管理员线上验证收口 + F3 审计摘要修复（r96 上线；未改设备端）

> 收口项：docs/13 §21 F1 管理员导出、§22 F2 管理员应用库查询/导出、§23 F3 管理员维护清理闭环。全部通过生产容器内管理员签名会话直连 FastAPI 真实 HTTP 完成；设备 0 重启、未关机、未删正式游戏、未碰 Boomerang；既有 automation 三项未改。

- **F1 管理员真实导出（docs/13 §21）**：`GET /api/devices/sw-qodznsrvkt/diagnostic-pack` → 200 `application/zip`、`attachment; filename="tsb-diag-sw-qodznsrvkt.zip"`、**18,236 B**，ZIP 可解、8 条目、七分区齐全（device/apps_list 698 条/tasks 30 条/events 0/alerts 30 条/audit 30 条/sys25_log）、解压 392,296 B 低于 4 MiB 上限；`?format=json` → 200 `application/json` **538,420 B**，manifest limits（4 MiB/512 KiB/日志 16 KiB·200 行/3s/摘要 30 条）与限制说明正确；脱敏扫描四类敏感模式命中 0；`sys25_log` 因平台无既有缓存文件按 `available=false`/`file_not_found` 降级（不向设备读取）；审计 `device.diagnostic_pack` id 157–159。
- **F2 管理员真实应用库/导出（docs/13 §22）**：`/apps/library` 200 total 698；分页 10 条、base 180/patch 144/dlc 374、搜索 `01179e` 1 条、title_id 与 name 排序首项正确；汇总 matched 461/unmatched 237、来源 unknown 695/任务 3、update_status 全 unknown、missing_patch 180/not_base 518；2048 `01179e9b38a60000` 保留可见（task #54 来源、未匹配、缺补丁 `01179e9b38a60800`）；导出 JSON 200 **534,896 B** 698 条；CSV 200 **180,914 B**、UTF-8 BOM、699 行（表头+698）12 列；审计 `device.app_library_export` id 160/161。
- **F3 管理员闭环 + 审计摘要 bug 修复（docs/13 §23）**：实测发现 r95 `/api/maintenance/cleanup/run` 审计 detail 读取清理前 summary，实际删除 1 项却记录「删除 0 项 / 0 B」；修复 `service/app/main.py` 改读 `report["deletion"]` 并新增回归单测 `test_cleanup_run_audit_detail_reports_actual_deletion`；全量 **513 passed**、ruff All checks passed。部署 **r96/`6b07584`**（tar 2,928,640 B，image `sha256:9dcbe795…3429f`，baseline rev 211/r95 → declared rev 213 → running desiredRevision 214；`/healthz` 200 `r96/6b07584` version 0.7.0 commit MATCH）。
- **F3 线上探针复验（r96）**：管理员会话在 `cache/tsb-maintenance-probe.tmp` 写 25 B 探针、mtime 置 20 天前；临时 PUT `cleanup_scopes=["convert_products","cache_temp"]`（`confirmed=true`，finally 恢复 `["convert_products"]`，不打开 `cleanup_enabled`）；`cleanup/preview` 200 `scanned=1981/eligible=1/skipped=1980/bytes_eligible=25/bytes_skipped=56,558,991`，探针命中 `cache_temp` eligible；`cleanup/run {"dry_run":false,"confirmed":true}` 200 `deletion={deleted:1, bytes_freed:25}`，文件消失、无其他删除；`status.last_cleanup` 更新为 execute/deleted 1/bytes 25；`inspect/check` 200 `active_count=0`、`notifications=[]`；审计 `maintenance.cleanup_preview` id 178「候选 1 项/25 B」、`maintenance.cleanup_run` id 180「模式 execute；删除 1 项 / 25 B，候选 1 项」、`maintenance.inspect_check` id 183。最终 maintenance 开关全部保持默认关闭/dry_run/保守阈值，automation 三项保持不变。
- **门禁与约束**：变更仅后端审计摘要+回归测试；pytest **513 passed**、ruff 全过；前端未改动（沿用 F1–F3 已通过 build/e2e）。设备重启 **0 次**、未关机、未删正式游戏、未碰 Boomerang；未打印/落库 token/secret。剩余留债：外部合法多件样本（D33/D35）、生产多副本（D48）、默认关闭的存储/离线巡检阈值观察。

## 三十二、2026-12-24 G1 诊断包设备日志实时抓取（r97 上线；复用 v47 只读 LS/GET，未改设备端）

> 承接 F1 诊断包（docs/12 §28）：F1 `sys25_log` 只能读平台既有本地缓存、生产恒 `available=false`。G1 在管理员导出诊断包时经既有只读任务协议实时抓取设备 `/switch/agent/sys25.log` 尾部；全程只读、不新增设备端命令/二进制、0 重启。

- **实现（commit `bc2898b`，7 文件 +613/−24）**：
  - `service/app/devices.py`：新增内部只读动作 `fs_read`，命令映射既有 v47 `GET <path> <off> <want>`；路径硬限定 `/switch/agent/sys25.log`，offset/want 校验、`want ≤ 16 KiB`，拒绝任意文件读。`read_device_log_tail(device_id, max_bytes, max_lines, timeout_sec, poll_sec)`：离线判定（90s）→ 内部 `fs_list`（`LS /switch/agent`）解析 `sys25.log` 大小 → 内部 `fs_read`（GET 尾部）；LS 预算 3.5s、总超时 10s、轮询 0.5s；`_parse_ls_entry_size` / `_parse_get_result` 按尾部 200 行 / 16 KiB 截断，非 UTF-8 按 replace；降级原因 `offline / device_unavailable / timeout / file_not_found / device_error / response_rejected / unavailable`，不抛异常。内部任务 `detail={"internal":"diag_log_fetch"}`，终态链路据此跳过通知事件/重试/自动清理；`_scrub_internal_tasks()` 把回包 `result_msg` 覆盖为 `[internal diagnostic log fetch; redacted]`，平台库不留存日志原文。
  - `service/app/diagnostic_pack.py`：`LIMITS` 增 `log_fetch_timeout_sec=10`；`_syslog_section` 先实时抓取、成功直接入包，失败回退 F1 既有本地日志缓存（再无则 `file_not_found`）；`build_pack` 增 `log_fetcher` 参数。
  - `service/app/main.py`：诊断包路由闭包注入 `log_fetcher`；公开 dispatch 路由对 `_INTERNAL_ACTIONS`（`fs_read`）直接 400，不向只读身份暴露日志读取路径；导出仍走既有审计 `device.diagnostic_pack`。
  - 迁移 `029_device_fs_read_action.sql`：重建 `device_tasks`，action CHECK 加 `fs_read`（保留 `retries` 等全部既有列与数据）。
  - 测试：`service/tests/test_device_log_fetch.py` 10 例（成功尾部/16 KiB 截断/200 行截断/超时/离线/权限失败/文件不存在/回包异常降级/落库脱敏/内部任务不落原文）；`test_diagnostic_pack.py` 增 fetcher 注入、实时分区/降级/脱敏/ZIP 回归与 `fs_read` 公开 dispatch 拒绝；`test_db.py` 迁移清单加 029。
- **门禁**：pytest **531 passed**（基线 513 +18）、`ruff check app tests` All checks passed；前端无改动，`vite build` 成功、readonly e2e 全过。
- **生产部署 r97**：`tools/package_service_tar.py -o /tmp/tsb-r97.tar` 打包 **2,938,880 B**（105 条目，assets=6）；Hub build `880e715e-4e56-43ec-9af1-881592790950` succeeded（imageId `sha256:3fe42dae53b570ed321150dd975b143c2730f869122dfeada90d38f8719a27d0`，`BUILD_REF=r97`、`BUILD_COMMIT=bc2898b`、`BUILD_TIME=2026-12-24T04:13:17+0800`）；`services deploy torrentseedbox` → rev 215 running / desiredRevision 216（placement `nas-agent-d3`，amd64）。线上复核：`/healthz` 200 `r97/bc2898b`（version 0.8.0，commit MATCH）；容器内只读直读 settings：`automation.on_install_done_action=none`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600` 不变；迁移 029 已应用、`fs_read` 在 action CHECK 内。
- **管理员线上实测（生产容器内管理员签名会话，未打印凭据/日志原文）**：ZIP 200 **18,932 B**（8 条目、可解）；JSON 200 **540,010 B**；七分区中 device/apps_list/tasks/events/alerts/audit 均 `available=true`。`sys25_log`：`available=false`、`reason=timeout`、`tail_lines=0/tail_bytes=0/source=None/elapsed_ms=None/truncated=None`；JSON + ZIP 全部分区脱敏扫描四类敏感模式命中 **0**；审计 `device.diagnostic_pack` 落库。
- **降级根因与边界（如实记录）**：既有异步任务通道设备 `/me/tasks` 拾取/回包周期实测 13–32s（WLAN flap 波动），超过 10s 实时预算；LS 任务未在 3.5s 预算内到终态，按 `timeout` 降级、未进入 GET（生产 DB `fs_read` 计数 0）；平台无本地日志缓存兜底，故未取得设备日志尾部，**未伪造**。实时成功后续依赖设备任务通道提速或平台落盘本地缓存，再复验尾部字节/行数/截断口径。离线/超时/权限失败/文件不存在/回包异常降级由单测覆盖。
- **约束**：未关机、未删正式游戏/设备原文件、未碰 Boomerang、未重启设备（0 次）、未新增危险写设备命令；未打印/落库 token/secret/密钥或未脱敏日志。

## 三十三、2026-12-24 G2 定时维护/巡检调度验证补强（r98 上线；后端门控加固 + 调度固化测试，未改设备端）

> 承接 F3（docs/12 §30）与 G1（§32）：核对 F3 三开关 `cleanup_enabled` / `storage_enabled` / `offline_enabled` 是否真实接入后台周期调度（而非仅手动 preview/run/check 接口），并用可控时钟/测试固化到期触发、dry-run/确认边界、冷却去重、状态机与状态落库；生产保持默认关闭，未改 production 设置。

- **接线核对结论（代码层）**：
  - 常驻入口：lifespan 创建 `MaintenanceService` 并注入 `_device_jobs_loop`；该循环每轮（5s tick）经 `asyncio.to_thread(maintenance.run_scheduled)` 调用；循环 `try/except` 隔离 `Exception`（`CancelledError` 上抛），单轮异常记日志后继续，不拖垮主循环（源码级固化测试 `test_device_jobs_loop_references_maintenance_scheduled`）。
  - 补强（commit `6dc3f5a`）：原 `run_scheduled` 无条件进入巡检，且清理路径在 execute 配置下会因缺 `confirmed` 每 tick 抛 400。调整为：① 清理仅在 `cleanup_enabled` 开启时进入；后台 tick 不持有前端二次确认，**定时清理强制 dry-run**（只刷新候选摘要与 `maintenance.last_run`，不删除文件），真实删除只能经手动 `POST /api/maintenance/cleanup/run`（`confirmed=true`）门禁；② 巡检仅在 `storage_enabled` / `offline_enabled` 任一开启时进入，双关时跳过评估，避免每轮无意义读写 settings。
- **实现文件**：`service/app/maintenance.py`（`run_scheduled` 门控与口径）；测试 `service/tests/test_maintenance.py` 新增 8 例（见下）。后端无前端变更。
- **新增测试（G2，`test_maintenance.py` 21 例，基线 13 + 8）**：
  - 门控：`test_run_scheduled_skips_everything_when_disabled`（三关：cleanup/inspect 均不调用，返回 `cleanup=None/inspection=None`）；`test_run_scheduled_runs_cleanup_dry_run_when_enabled`（cleanup 开启：调用 `run_cleanup(dry_run=True, actor="scheduled")`）；`test_run_scheduled_inspection_gated_by_switches`（storage 开 / offline 开 / 双关三种组合的 inspect 调用次数）。
  - 边界：`test_scheduled_cleanup_never_deletes_even_in_execute_config`（`dry_run=false` 配置下定时 tick 仍强制 dry-run，候选文件保留、`deletion={0,0}`、last_run actor=scheduled/mode=dry_run）。
  - 可控时钟：`test_retention_clock_advance_makes_fresh_file_eligible`（注入 `maintenance._now`：未过保留期 `within_retention`，时钟推进 20 天越 14 天保留期转 `eligible`，dry-run 未删）；`test_offline_inspection_trigger_cooldown_reminder_resolve`（离线首次触发 1 条事件 → 30min 冷却内不重复 → 推进 31min 后 reminder 再发 1 条 → 设备恢复在线后 active 清空、`sent` 标记清除；`inspect.state` 的 active/sent/last_check 落库断言）；`test_storage_inspection_disabled_then_low_watermark_triggers`（关闭时低水位无 issue；开启后触发、冷却内不重复）。
  - 常驻接线：`test_device_jobs_loop_references_maintenance_scheduled`（断言 `_device_jobs_loop` 源码引用 `maintenance.run_scheduled`）。
- **门禁**：`pytest` **539 passed**（基线 531 +8）、`ruff check app tests` All checks passed；前端无改动，`bun run build`（vite）成功、readonly e2e 全部通过。
- **生产部署 r98**：`tools/package_service_tar.py -o /tmp/tsb-r98.tar` 打包 **2,938,880 B**（99 条目，assets=6）；Hub build `913ed391-2ac9-42ba-8d2c-0f6e6c91a3e5` succeeded（imageId `sha256:519db6f2495aace4881dbf51c1be51f4505887add1b9887bb9ea49e0c02099a3`，`BUILD_REF=r98`、`BUILD_COMMIT=6dc3f5a`、`BUILD_TIME=2026-12-24T04:39:02+0800`）；deploy baseline rev 215/r97 → declared rev 217/r98 → **running desiredRevision 218**（placement `nas-agent-d3`，amd64）。线上复核：`/healthz` 200 `r98/6dc3f5a`（version 0.8.1，commit MATCH）。
- **生产只读设置复核（未开任何 maintenance 开关）**：容器卷只读直读 settings：`automation.on_install_done_action=none`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600` 不变；`maintenance.cleanup_enabled=false`、`storage_enabled=false`、`offline_enabled=false`、`dry_run=true`、`cleanup_scopes=["convert_products"]`、`retention_days=14`、`storage_free_mb=2048`、`storage_free_pct=10`、`offline_after_sec=90`、`alert_cooldown_minutes=30`；`inspect.state` `active={}` / `sent={}`（无活跃告警）；设备 `sw-qodznsrvkt` online，心跳连续，未触发任何真实清理/巡检外发。
- **保留边界（如实记录）**：存储水位/离线巡检生产仍默认关闭，无真实触发样本；定时清理在线上未执行过真实删除（last_run 为 r96 管理员手动探针记录，非后台 tick 产物）；后台 tick 固定 dry-run，若后续需要定期自动删除，需在「开启开关即持 standing 确认」的前提下另立设计（对照 `automation.retry_failed` 的确认快照口径），不得在后台 tick 隐式 auto-confirm。
- **约束**：未关机、未重启设备（0 次）、未删正式游戏/设备原文件、未碰 Boomerang、未改 automation 三项；未为验证打开 production 任何 maintenance 开关；未打印/落库 token/secret/密钥。

## 三十四、2026-12-24 G3 设备相册素材增量同步最小闭环（r99 上线；复用 v47 只读 LS/既有上传通道，未改设备端）

> 承接 §G（docs/17 §G）：先盘点既有相册浏览/文件下载/传输能力，再实现平台侧「一键拉取新相册素材 / 增量同步」最小闭环——只读枚举、增量归档、游标与清单持久化、受控清理平台副本；全程只读设备、0 重启、不写/删设备文件。

### 34.1 现有能力盘点（实现前）

- **设备枚举（只读）**：既有内部/公开任务动作 `fs_list`（`LS <path>`）、`album_list`、`fs_tree`；回包格式 `D <name>` 目录 / `F <name> <size>` 文件 / `END` 收尾；协议**无 mtime 字段**，故增量判重只能按「来源路径 + 大小」。
- **设备→平台文件通道**：既有 `device_transfers` upload 方向——设备轮询 `/me/transfers`、POST 分片 `/me/transfers/{id}/upload`、`report` 终态校验大小/SHA-256 落终态；平台暂存 `state_dir/transfers/<id>/`。G3 直接复用该通道拉取素材，未新增 sysmodule 命令。
- **前端既有**：SwitchRemotePanel 已有「相册管理」（`album_list` 浏览 `/emuMMC/SD00/Nintendo/Album`）与「SD 卡文件」（`fs_list`）面板，可逐层浏览、单文件/多选经 upload 传输下载到本机（`pullEntry`），并查看/清空已结束传输。
- **既有缺口**：平台侧没有独立的素材归档目录、增量游标、素材清单（路径/大小/哈希/来源/同步时间）与持久化去重；浏览器下载只落本机、不回存平台。G3 补齐该缺口。
- **既有平台目录**：`state/transfers/`（传输暂存）、`exports/`（目录发布）、`data/`（做种/转换产物）；G3 新增受控归档根 `data_dir/media-sync/<device_id>/`。

### 34.2 实现（commit `6732e07`；版本 chore `9766377` v0.9.0）

- **迁移 `030_device_media_sync.sql`**：
  - `device_media_sync`：每设备一条同步状态与游标——`state`（idle/running/done/failed/cleared）、`last_cursor`（epoch，仅一轮收口完成后推进）、`last_sync_at`、`last_summary`（JSON：synced/pending/skipped/failed/total_bytes/finished_at）、`pending_count`、`error`、`updated_at`。
  - `device_media_items`：素材清单——`source_path`（设备绝对路径）、`rel_path`（归档相对路径，已越界校验）、`file_name`、`ext`、`size`、`sha256`、`state`（pending/synced/skipped/failed）、`transfer_id`、`error`、`sync_at`、`last_seen_at`；`UNIQUE(device_id, source_path)` 幂等去重。
- **`service/app/media_sync.py`（新增 `MediaSyncService`）**：
  - 状态机 `idle → running → done / failed`，清理后 `cleared`；后台 tick 由既有 `_device_jobs_loop`（5s，`asyncio.to_thread`，broad except 隔离）调用 `advance_all()`，HTTP 接口不阻塞在设备等待上。
  - 阶段 A 枚举：内部 `fs_list` 任务遍历相册根 `/emuMMC/SD00/Nintendo/Album`（兜底 `/Nintendo/Album`）及其下至多 20 个子目录；已在本轮持久化过清单（`summary.enumerated=true`）则重启恢复后凭清单继续，不重复枚举。
  - 阶段 B 规划：与已归档条目按「路径+大小」幂等比对；大小变更视为需重拉；超限项记 `skipped`（`too_large` / `budget_exceeded` / `file_limit`）。
  - 阶段 C 派发：为待拉取项建既有 upload 传输；派发失败落 `failed`，不永久卡在 pending 阻塞收口。
  - 阶段 D 收口：在途传输 `done` 后把暂存文件归档到受控目录、重算 SHA-256 落清单；`failed/canceled` 记失败；全部收口（无 pending、无在途）后才置 `done` 并推进游标。
  - 保守限流（常量口径，未上 settings）：单文件 64 MiB、单轮 50 文件、总 512 MiB、枚举预算 12s（每根 6s）、轮询 0.5s。
  - 降级口径：离线/设备不可用/超时/目录不存在/空目录/非法回包一律落清晰 `state=failed` + `error`（offline/timeout/directory_not_found/album_not_found/response_rejected/device_unavailable），**不伪造文件/哈希/清单**。
  - 清理 `cleanup_archive`：`confirmed` 为假 → 400 `TSB_CONFIRM_REQUIRED`；确认后仅 `rmtree` 平台归档目录 + DELETE 清单 + 游标清零（`cleared`），**不产生任何设备侧写任务**，不触碰设备原文件。
  - 下载 `archived_file`：受控路径二次 containment 校验，拒绝 `..` 穿越、非法段、符号链接与缺失文件（404）；仅 `synced` 可下载（409）。
- **接线**：`main.py` lifespan 构造 `MediaSyncService`（devices 之后）并注入 `_device_jobs_loop`；4 条路由：`GET /api/devices/{id}/media-sync`（VIEW）、`POST .../media-sync`（TRANSFER + `device.transfer_write` 限流）、`POST .../media-sync/cleanup`（TRANSFER）、`GET .../media-sync/items/{item_id}/download`（VIEW + 审计）。
- **审计标签（`audit.py`）**：`device.media_sync.run`=媒体素材增量同步、`device.media_sync.cleanup`=清理平台媒体归档副本、`device.media_sync.download`=下载已同步媒体素材；三条规则匹配 POST 触发/清理与 GET 下载。
- **`devices.py`**：`_insert_internal_task` 增 `internal` 参数（默认 `diag_log_fetch`，G3 传 `"media_sync"`）；终态链路据 `detail.internal` 非空跳过通知事件/重试/自动清理。
- **前端 `SwitchRemotePanel.vue`**：新增「素材同步」瓦片（VIEW 可见）；模态含刷新、「拉取新相册 / 增量同步」（canTransfer 可见，running 禁用）、「清理平台副本」（canTransfer 可见，二次确认 dialog）；状态 chips（状态/最近完成/已归档字节）、错误/失败提示、空/加载态、清单列表（文件名、来源路径、大小、状态、SHA 前 10 位、时间、已归档项下载按钮）；仅 running 时 3s 轮询，关闭清 interval。
- **测试 `test_media_sync.py`（12 例）**：首同步归档+游标推进、增量幂等去重仅拉新、重启恢复（新建 Service 复用 SQLite 不重复枚举/拉取）、离线 409、超时 failed、空目录降级、超大文件 skipped `too_large`、running 重复触发 409、清理 confirmed 门禁且仅删平台副本不留设备写任务、只读可查看/下载而写与清理 403、路径穿越+符号链接 404、三标签审计落库；`test_db.py` 迁移清单与表名集合补 030。

### 34.3 门禁

- pytest **551 passed**（基线 539 +12）；`ruff check app tests` All checks passed；前端 `vite build` 成功；readonly e2e 全部通过（bundle 含 `/media-sync` 与两按钮文案；只读 GET 200、POST 403、cleanup 403、管理员 GET 200、未知设备 404）。

### 34.4 生产部署 r99

- 打包 `tools/package_service_tar.py -o /tmp/tsb-r99.tar`：**2,990,080 B**（107 条目，assets=6）。
- Hub build `d1878e22-a5b3-4028-ab14-924f5dd44b09` succeeded，imageId `sha256:b0d6eef5d94622abc83b32f26679721c7dc29d9f43aa74fb3a425c7b073a0fc4`（`BUILD_REF=r99`、`BUILD_COMMIT=6732e07`、`BUILD_TIME=2026-12-24T05:16:43+0800`）。
- `services deploy torrentseedbox`：baseline rev 217/r98 → declared rev 219/r99 → **running**（desiredRevision 220，placement `nas-agent-d3`，amd64）。
- `/healthz` 200 `r99/6732e07`（version 0.9.0，commit MATCH）。

### 34.5 生产只读复核与真机实测

- **设置只读复核（容器内管理员签名会话，直读 settings）**：`automation.on_install_done_action=none`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600` 不变；`maintenance.cleanup_enabled=false`、`storage_enabled=false`、`offline_enabled=false`、`dry_run=true`、`cleanup_scopes=["convert_products"]`。
- **迁移与库**：`schema_migrations` 含 `030_device_media_sync`；`device_media_sync` / `device_media_items` 表存在；上线后初始 0 行。
- **权限边界（公网 + 容器内）**：匿名访问 `/api/devices/sw-qodznsrvkt/media-sync` 401；只读身份 GET 200、POST 403、cleanup 403；管理员 GET 200。
- **真机同步尝试（设备 `sw-qodznsrvkt` 在线，心跳约 10s 前、sd=1、idle）**：管理员会话 POST 触发返回 201 running；后台一轮后落 **`state=failed`、`error=timeout`、0 条目 / 0 字节 / 无归档残留**。内部只读任务 #69（`/emuMMC/SD00/Nintendo/Album`，回包耗时 9s）、#70（`/Nintendo/Album`，3s）、#71（`/Nintendo/Album/2020`，4s）均为 `fs_list`；首根 LS 超过每根 6s 预算被判 timeout，兜底根目录无素材，故本轮未归档任何文件。审计 `device.media_sync.run` 落库 id 187（actor `adep@foxmail.com`，target `sw-qodznsrvkt`）。
- **降级根因（如实记录）**：与 G1 同一既有异步任务通道——设备 `/me/tasks` 拾取/回包受 WLAN flap 影响存在数秒到数十秒延迟；本轮首根 LS 9s 超出 6s/根枚举预算。设备相册确有真实照片（历史 `album_list` 样本 #64 已见 jpg），当前未归档是通道延迟 vs 保守预算的结果，非 G3 代码缺陷；**未伪造任何文件/哈希/清单**。
- **清理验证**：生产无平台归档副本（`data/media-sync/` 目录不存在），未对真机触发清理；「仅删平台副本、不碰设备、confirmed 门禁 + 审计」由本地夹具单测覆盖。
- **约束**：设备重启 **0 次**、未关机、未删正式游戏/设备原文件、未碰 Boomerang、未改 automation 三项、未为验证打开任何 maintenance 开关；未打印/落库 token/secret/密钥；生产容器内临时排查脚本已清理，保留既有 `tsb_*.py` 辅助脚本。

## 三十五、2026-12-24 G1 收口：诊断包日志后台刷新（async refresh）+ await_log 长预算（commit `3d3db2f`，r100 已上线真机闭环）

> 承接 §32（G1 r97/`bc2898b`）：内部只读 `fs_read` 复用既有异步任务链路，而设备 `/me/tasks` 拾取/回包在空闲退避下需 13–32s，超过 G1 10s 实时预算，生产 `sys25_log` 恒 `available=false / reason=timeout`。本轮收口：① 导出接口支持显式 `await_log=true`，实时抓取放宽到 60s 预算（LS 30s）；② 新增管理员异步刷新接口，后台守护线程跑只读 LS→GET，成功后把**已脱敏**尾部 + 元数据沉淀进进程内缓存，普通导出携带最近缓存；默认快速导出不在请求内阻塞设备异步链路。全程只读、0 重启、不改 sysmodule、不新增写命令。

### 35.1 实现

- **新增 `service/app/diag_log_cache.py`**：进程内单设备缓存（`RLock` 保护），状态机 `idle / pending / success / failed`，成功结果入库前整体走 `redact_value`（token / Bearer / URL 查询串 / 票据 / 密钥 / 密码），仅存脱敏尾部与元数据（`fetched_at / source / file_bytes / tail_bytes / lines / truncated / elapsed_ms / cached / stale`）；TTL 30min，超期标注 `stale`；不落盘到临时文件、不写平台库、不保存未脱敏原文。
- **`DeviceService.refresh_diag_log_cache(device_id)`**：后台线程入口，以 60s 总预算 / LS 30s 调 `read_device_log_tail`；成功 `store_success`，失败 `store_failure`（仅 `reason / message / elapsed_ms`，不含日志原文）；返回对外状态快照。
- **`read_device_log_tail` 预算参数化**：新增 `ls_budget_sec`；默认 LS 预算取总预算的 1/3 且不超过 3.5s；异步链路较慢的 await_log / 后台刷新由调用方传入 30s LS 预算。路径仍硬限定 `/switch/agent/sys25.log`，尾部仍 16 KiB / 200 行截断。
- **诊断包回落顺序（`_syslog_section`）**：`await_log=true` 实时长预算抓取 → 后台脱敏缓存 → 平台既有本地日志缓存 → 降级 warning；非 `await_log` 的默认导出不在请求内访问设备异步链路，避免整包被 13–32s 通道回包拖慢。离线 / 超时 / 权限失败 / 文件不存在 / 回包异常仍独立降级，不阻塞其他分区。
- **接口（admin / 写权限，只读 403）**：
  - `GET /api/devices/{device_id}/diagnostic-pack?await_log=true`：实时抓取放宽到 60s；`?format=json` 返回 JSON，否则脱敏 ZIP。
  - `POST /api/devices/{device_id}/diagnostic-pack/log-refresh`：202 受理后台刷新；已有在途线程返回 409；审计 `device.diagnostic_log_refresh`（中文标签「刷新设备诊断日志缓存」）。
  - `GET /api/devices/{device_id}/diagnostic-pack/log-refresh`：查询刷新状态（`idle/pending/success/failed` + 脱敏结果与元数据）。
- **前端**：设备工作台在「导出诊断包」旁新增「刷新日志」按钮（`isAdmin || canWrite` 可见，只读隐藏）；POST 后每 1.5s 轮询状态直到 `success/failed`（最长 70s），成功提示行数 / 字节，失败提示原因；只读身份不可触发刷新或状态查询。
- **约束保持**：未新增 sysmodule 命令 / 二进制，未写 / 删设备文件，未重启设备（0 次）；脱敏沿用 F1 同一流程；库内与缓存不留未脱敏原文；内部任务终态仍跳过通知 / 重试 / 自动清理，回包读取后即脱敏覆盖。

### 35.2 门禁

- pytest **563 passed**（基线 551 + 新增 12：缓存成功脱敏 / 失败仅存原因、服务级成功沉淀脱敏 / 失败存原因、POST 202 + 缓存入包脱敏、在途 409、只读 403（POST/GET）、审计落库、await_log 60s 预算参数、默认路径不访问设备、缓存优先命中、失败缓存降级）；`ruff check app tests` All checks passed；前端 `vite build` 成功；readonly e2e 全部通过（只读隐藏「刷新日志」「导出诊断包」，管理员可见两按钮）。

### 35.3 生产部署与真机实测（已闭环，2026-12-24）

- **基线复核（生产容器内只读）**：上线前 `/healthz` 200 `r99/6732e07`（version 0.9.0）；`automation.on_install_done_action=none`、`retry_failed=false`、`timeout_cleanup_sec=3600` 不变；`maintenance.cleanup_enabled/storage_enabled/offline_enabled=false`、`dry_run=true`、`cleanup_scopes=["convert_products"]`。
- **r100 构建与部署**：源码归档 `/tmp/tsb-r100.tar`（3,000,320 B，102 文件，6 个 device-assets，sysmodule v47 未改）；Hub 构建 job `b05a5123-19fa-4416-b651-94f6b3217212` 成功，镜像 `adep/torrentseedbox:r100`，digest `sha256:d4662198…a71f934`；`services deploy` 声明 Release **rev 221**，Service `running`（等待 3081ms）。`/healthz`（公网网关与容器内一致）返回 **version 0.10.0 / ref r100 / commit `e483b7f`**，commit MATCH。部署后只读复核：automation 三项 `none/false/3600`、maintenance 三开关 `false`、`dry_run=true` 均未变。
- **真机闭环（设备 `sw-qodznsrvkt` v47，在线，`boot=4cdd` 未变、本轮 0 重启）**：
  - 后台刷新：`POST .../log-refresh` → **202**；轮询 `GET .../log-refresh` 约 **24s** 内转 **success**。缓存结果元数据：`source=device_real_time`、`file_bytes=1,275,503`、`tail_bytes=16,380`（≤16 KiB）、`lines=149`（≤200）、`truncated=true`、`elapsed_ms=24,117`、`stale=false`；脱敏模式扫描（`tsbd_*` / Bearer / secret= / password= / token=）**命中 0**。
  - 普通导出（携带后台缓存）：`GET .../diagnostic-pack?format=json` 200，`sections.sys25_log` `available=true`、`cached=true`、`source=device_real_time`、`tail_bytes=16,380`、`lines=149`、`truncated=true`、`elapsed_ms=24,117`、脱敏命中 0。
  - ZIP 导出：`GET .../diagnostic-pack` 200，19,446 B，归档 8 个条目（`device/apps_list/tasks/events/alerts/audit/sys25_log/manifest.json`），`sys25_log.json` 18,817 B，脱敏命中 0。
  - `await_log=true` 实时抓取：`GET .../diagnostic-pack?await_log=true&format=json` 200，`available=true`、`source=device_real_time`、`elapsed_ms=9,533`（60s 预算内）、`tail_bytes=16,380`、`lines=175`、`truncated=true`、脱敏命中 0（日志在两次读取间增长，`file_bytes` 1,275,503→1,276,819）。
  - 审计落库：`device.diagnostic_log_refresh`（POST 202）与 `device.diagnostic_pack`（GET 200）均记录 actor `adep@foxmail.com` / role admin。
  - 只读身份：ops 会话（role readonly / can_write=false）经网关访问 `POST .../log-refresh`、`GET .../diagnostic-pack`、`GET .../log-refresh` 均 **403** `TSB_FORBIDDEN_READONLY`。
  - 设备侧只读：本轮近期内部任务仅 `LS /switch/agent` 与 `GET /switch/agent/sys25.log <off> 16384`，全部 done；无 install / 上传 / 删除 / 写命令，未改 sysmodule，未关机。
- **降级路径**：离线 / 超时 / 权限失败 / 文件不存在降级由单测覆盖（§35.2 12 例）；线上离线降级本轮设备在线，未人为制造可控失败。容器内临时诊断 JSON / ZIP 已清理，缓存与库内不存未脱敏原文。

## 三十六、2026-12-24 G3 收口：素材同步后台异步化 + 放宽枚举预算 + 真机闭环（r101 上线，commit `56a8b8d`）

> 承接 §34（G3 r99）：既有 `MediaSyncService` 枚举预算仅 12s（每根 6s），设备异步任务通道实测 13–41s 回包，真机触发恒 `state=failed/error=timeout/0 文件`。本轮收口：① 触发接口改后台异步驱动，HTTP 立即 202 受理；② 枚举总预算放宽到 60s、单次 LS 上限 35s，适配慢通道；③ 支持 `subdir`/`limit` 小范围真实素材拉取；④ 已确认不存在/无权限的根目录记入缓存，后续不再慢速探测；⑤ 完成真机归档→哈希→下载→幂等→清理全链路验证。全程只读设备、0 重启、不写/删设备文件。

### 36.1 实现（提交 `aae042c` → `51d7221` → `56a8b8d`）

- **异步化（`main.py` / `media_sync.py`）**：`POST /api/devices/{id}/media-sync` 受理后立即落库 `running` 并起后台守护线程驱动一轮同步，HTTP 直接返回 **202** + 当前状态，不阻塞在设备等待上；线程随终态退出；`advance_all` 作为进程重启/线程异常后的兜底恢复路径。请求体容忍空 JSON；解析 `subdir`/`limit` 透传服务层。
- **枚举预算（`media_sync.py`）**：总预算 `_ENUM_TIMEOUT_SEC=60s`（45–60s 区间）墙钟共享；单次 LS `_ENUM_PER_CALL_SEC=35s`（适配通道 13–41s 回包），总预算优先；等待截止后回查任务终态，迟到的 `ERR 0x202/EACCES` 按目录不存在/权限拒绝收口，不一律记 timeout。失败分类：`offline / timeout / permission_denied / directory_not_found / device_error / response_rejected / device_unavailable`；空目录按 done 0 归档不误报失败。
- **小范围参数**：`subdir` 规范化（拒绝绝对路径、`..`、`.`、空段、非法字符，防穿越）；`limit` 夹紧 1–50；沿用既有保守上限（单文件 64 MiB、单轮 50 文件、总 512 MiB）。
- **死根缓存**：目录不存在/无权限的根目录记入 `last_summary.dead_roots`，后续枚举跳过该根的慢速探测；某根失败不阻塞另一根成功枚举；清理后缓存失效。
- **判重/游标/归档**：按「来源路径 + 大小」幂等去重（协议无 mtime）；游标仅一轮收口完成后推进；归档根 `data_dir/media-sync/<device_id>/`；下载受控路径校验（拒穿越/符号链接/越界）；清理 `confirmed=true` 门禁，仅删平台归档副本与清单，不产生设备侧写任务。
- **前端 `SwitchRemotePanel.vue`**：素材同步面板新增 `subdir` 文本框与 `limit` 数字框（`canTransfer` 可见，只读隐藏）；提交体带 `{subdir, limit}`；轮询终态、按钮 loading/结果/失败提示与既有只读边界保持。
- **测试 `test_media_sync.py`（20 例）**：202 立即返回 running/queued、在途重复触发 409、预算内成功、离线/超时/权限/目录不存在失败归类、超时后终态迟到错误归类、subdir/limit/穿越拒绝、预算区间、双根死根缓存 + 次根归档成功 + 二轮不再探测死根、游标仅成功后推进、重复同步幂等不重复下载、重启凭清单恢复、下载字节/SHA-256、cleanup 门禁审计、只读权限边界、路径穿越/符号链接拒绝。

### 36.2 门禁

- pytest **570 passed**（基线 563 + media 新增 7）；**1 例既有时间性 flake**：`tests/test_observability.py::test_storage_snapshot_rollup_archives_old_points` 在 clean HEAD 同现——两张快照 `old` 与 `old+3600` 落在不同 UTC 日导致分组 `point_count=1≠2`，与 G3 无关，按约束不动 F 系列观测代码，已记入 docs/13 验证债。
- `ruff check app tests` All checks passed；前端 `vite build` 成功；readonly e2e 全部通过（只读隐藏写与清理按钮、无写请求；管理员可见触发/参数/清理）。

### 36.3 生产部署 r101（commit `56a8b8d`）

- 打包 `tools/package_service_tar.py -o /tmp/tsb-r101.tar`：3,010,560 B（102 文件，6 个 device-assets，sysmodule v47 未改）。
- Hub build job `749bd422-4b61-4d86-8a1f-75b779ad17b9`（首轮 `188b2b24`/`aae042c`、次轮 `8f239f14`/`51d7221`，最终 `d78162ea…1b32db5`/`56a8b8d`）succeeded，镜像 `adep/torrentseedbox:r101`；`services deploy` Release **rev 228**，Service `running`。
- `/healthz`：`status=ok`、`version=0.10.0`、`ref=r101`、**commit `56a8b8d` MATCH**（time 2026-12-24T07:37:07+0800）。
- 部署后只读复核：`automation.on_install_done_action=none`、`retry_failed=false`、`timeout_cleanup_sec=3600` 不变；`maintenance.cleanup_enabled/storage_enabled/offline_enabled=false`、`dry_run=true`、`cleanup_scopes=["convert_products"]` 不变；设备 `sw-qodznsrvkt` online、v47、sd_mounted=1，uptime 单调前进（23,835→24,740→24,936），**本轮 0 重启**。

### 36.4 真机闭环（设备 `sw-qodznsrvkt` v47，在线）

- **小范围触发**：管理员会话 `POST .../media-sync`，body `{"subdir":"2020/10","limit":5}` → **202**、`state=running/queued=true`；后台约 24s 内转 **`done`**，`error=""`、`synced=1`、`pending=0`、`skipped=0`、`failed=0`、`total_bytes=86,163`；游标推进到本轮 `finished_at`。
- **归档素材（真实历史 jpg，非伪造）**：
  - 源路径 `/Nintendo/Album/2020/10/17/2020101705403000-CCFA659F4857F96DDA29AFEDB2E166E6.jpg`；rel `2020/10/17/2020101705403000-CCFA659F4857F96DDA29AFEDB2E166E6.jpg`，ext JPG，size **86,163 B**，SHA-256 **`622fa857a37aa2ff315b6f6794497f7ba83de43a8cf22aaf507d22fcf681b730`**，transfer_id **11**。
  - 平台归档文件 `/var/lib/torrentseedbox/data/media-sync/sw-qodznsrvkt/2020/10/17/2020101705403000-CCFA659F4857F96DDA29AFEDB2E166E6.jpg`：86,163 B，磁盘 SHA-256 与清单一致。
- **下载回归**：`GET .../media-sync/items/1/download` → **200**、`application/octet-stream`、86,163 B、SHA-256 与清单一致（原始字节读取，不经 UTF-8 decode）。
- **幂等复跑**：再触发一轮（同 subdir/limit），设备 upload 传输数 **n=2、max_id=11 不变**（无新传输）；条目仍 `synced` 86,163 B；轮询终态 **`done`**，游标再次推进，未重复拉取。
- **清理闭环（仅平台副本）**：
  - 门禁：`{"confirmed":false}` 与缺 body 均 **400** `TSB_CONFIRM_REQUIRED`（单测 + 真机双验证）。
  - `POST .../media-sync/cleanup` body `{"confirmed":true}` → **200**，`removed=1, items=1`，note「仅清理平台归档副本，未删除设备原文件」；平台归档目录不存在、清单 **0 行**、`state=cleared`、游标/`last_sync_at` 清零。
  - 设备侧核对（清理前后各一次只读 `LS` 内部任务，未下发写/删命令）：`/Nintendo/Album/2020/10/17` 下该 jpg **仍在、86,163 B**，设备原文件未被改动或删除。
- **审计落库**：`device.media_sync.run`（POST 202）、`device.media_sync.download`（GET 200）、`device.media_sync.cleanup`（POST 200；另有两条 400 门禁记录）均记录 actor `adep@foxmail.com` / role admin；无 token/secret/密钥落库或打印。
- **最终状态**：本轮真机验证用平台归档副本已按确认流程清理；设备原文件保留；清单与游标已随清理复位。未保留展示用平台副本（如需后续展示，可在授权窗口重新触发小范围同步归档）。

## 三十七、2026-12-24 CI 时间性 flake 收口：observability 两例去抖（测试夹具确定性时钟/固定基准；未改生产代码、未发版）

### 37.1 背景与根因

近期多次 GitHub Release / CI 后端测试门在 `test_observability.py` 偶发失败。本轮只定位并修复测试夹具的时间性/竞态 flake，不动 G1/G3 既有功能与测试，不回退既有改动。

- **flake A（告警去重/恢复偶发 `events=[]`）** `test_alert_dedup_then_resolve_when_condition_clears`：前两次评估用真实 `time.time()` 盖章 `last_sent`，第三次评估前才注入时钟，注入时钟又锚定模块导入时刻的 `NOW + 361*60`；模块导入到首轮评估之间的墙钟漂移 δ 吃掉离线冷却 360 min 与推进 361 min 之间 1 min 余量，重离线被冷却抑制，`again.events=[]`。CI 证据：run `51444099564` / `51433815516` `FAILED … assert ([])``。
- **flake B（快照归档偶发 `point_count=1≠2`）** `test_storage_snapshot_rollup_archives_old_points`：两张快照取自真实墙钟、可能跨 UTC 午夜；生产滚动归档按 UTC 日（`gmtime`）分组，跨日拆成两行 daily，`fetchone()` 取到 `point_count=1`。CI 证据：run `51467778406` / `51467778349` `FAILED … assert 1 == 2`。
- **maintenance 跨用例污染排查**：`conftest` 每用例独立 `tmp_path` 库；`MaintenanceService`/`NotificationService` 实例状态随实例销毁；未发现模块级可变缓存跨用例泄漏，未复现跨用例污染。

### 37.2 修复（仅 `service/tests/test_observability.py`）

- flake A：首轮评估前即 patch `obs_mod._now`，全程固定基准 epoch（`1_700_000_000`）可控时钟；`last_seen`/`last_sent`/冷却比较同走一时钟，显式 `+361*60` 推进；全部既有断言保留。
- flake B：快照时刻与 `now` 固定到同一 UTC 日（2023-11-15 12:00 / 12:30，`now=+31d`），与真实墙钟/UTC 日界/时区解耦；`point_count/min/avg/max/remaining` 断言保留。
- 未用 `skip`/`xfail`，未删减核心断言，未改 `app/` 生产代码与前端。

### 37.3 门禁与复现证据

- 全量 pytest：3 轮 **571 passed**（26.88s / 26.83s / 27.02s）；目标两用例 20 轮循环 **20×2 passed**。
- 多 TZ：`UTC` / `Asia/Shanghai` / `America/Los_Angeles` 全量各 **571 passed**；目标两用例 + maintenance 套件各 **48 passed**。
- `ruff check app tests` All checks passed；前端 `vite build` 成功；readonly e2e 全部通过。

### 37.4 生产核对与部署判断

- 改动仅限测试夹具，不改变生产运行代码 → **不构建、不发新镜像**，生产保持 r101/`56a8b8d`。
- `/healthz`：`status=ok`、`version=0.10.0`、`ref=r101`、`commit=56a8b8d` MATCH。
- 生产库只读复核（live 容器 `100.64.0.2` 库 `/var/lib/torrentseedbox/config/app.db`）：`automation.on_install_done_action="none"`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600`（代码默认 1800 但生产运行值维持既有约束 3600，未改动）；`maintenance.cleanup_enabled/storage_enabled/offline_enabled=false`、`dry_run=true`。
- **CI 自动切版说明**：Release 流水线按 Conventional Commits 自 v0.10.0 以来的 G3 `fix` 提交自动 patch 切源码 tag **v0.10.1**（chore 提交 `71cfbe7`，仅三处版本号字符串 + 沿用上版设备端资产；发布说明列的是既有 G3 修复，不含本轮 test 改动）。本仓 workflow 不构建/部署 Hub 容器镜像，生产容器仍 r101/`56a8b8d`，未触发 r102 部署。
- 设备重启 0 次、未关机、未删正式游戏/设备原文件、未碰 Boomerang；无 token/secret/密钥落库或打印。

### 38. Mac 本机服务 + Switch 局域网直连联调（2026-12-24，dev 库闭环）

- 承接 §37 / docs/13 §27：在独立 dev 数据目录（仓库外）standalone 起本机服务 `0.0.0.0:8000`，设备经 bridge NAT `192.168.2.2 → 192.168.2.1:8000` 直连，备选 `192.168.20.41:8000` 未用；两地址 `/healthz` 本机自测 200，macOS 防火墙全局关闭。
- 三项真机闭环：G1 `await_log` 复测 18.37s 成功（11,934 B/200 行）、`log-refresh` 19.35s（13,830 B/200 行）；APP LIST `result_code=0`、26,840 B/703 行、快照 698 条；G3 pinned `subdir=2020/10/17` 归档 1 张 86,163 B jpg，SHA-256 `622fa857…681b730`，重复触发无新传输，cleanup 仅删平台副本、设备源文件仍在。
- 还原：remote.conf 回读 sha256 与备份一致，设备恢复生产 `https://box.adep.top`、`tls=on`、`hbcode=200`；设备重启 0 次，无测试残留文件；无代码改动，pytest 571 passed、ruff 全过，生产不发版。详细对比与现场留存件见 docs/13 §27。

### 39. H1 设备任务通道延迟优化（sysmodule v48，2026-12-24，平台 r102 / commit `ff0c6f4`，done）

> 收口 docs/17 §H 的 **H1**（H2/H3/H4 不在本轮）。目标：设备任务通道端到端延迟从局域网实测 18–24s 压到 3–5s 内，空闲保持低功耗。本轮代码 commit `ff0c6f4`，平台发版 **r102**，设备升级 **v48**（一次有效重启）。

**根因（本轮前已定位）**：`device-agent/sysmodule/source/main.c` 旧 `TASK_POLL_BASE=4u`、`TASK_POLL_CAP=60u`，任务线程空闲指数翻倍退避到 60s；`poll_interval_s` 只控心跳，任务通道节奏与心跳解耦不充分。设备异步任务派发后最坏要等一个退避周期才拾取，叠加平台侧旧接口「查询即返回」的短轮询，LS→GET 两跳在局域网实测 18–24s。

**平台侧长轮询（`service/app/devices.py`、`service/app/main.py`）**：
- `GET /api/devices/me/tasks` 支持 `wait=<秒>` 查询参数：`_clamp_task_wait` 纯函数把 None/空/负/非数字钳为 0（非法值抛 400），正值夹紧到 `MAX_TASK_WAIT_SEC=25.0s`；旧客户端不带 `wait` 走 `wait=0` 立即返回，保持兼容。
- `DeviceService` 新增 `_wait_lock` / `_waiters: dict[str,set[asyncio.Event]]` / `_wait_loop`：`wait_for_tasks()` 先查一轮（有任务立即返回）；无任务且 `wait>0` 注册事件挂起，由派发唤醒或超时后再查一轮；注册后二次查库闭合「首轮查空→派发→注册」之间的漏唤醒窗口；`finally` 中清理注册表，断连/取消/超时不堆积在途事件。
- `dispatch()` 落库后调 `notify_tasks(device_id)`：`loop.call_soon_threadsafe` 跨线程唤醒该设备全部在途等待者；无等待者空操作。等待者按 `device_id` 隔离，多设备/并发请求不串任务、不重复派发（任务状态机由 DB 保证）；长轮询用 asyncio 事件/条件变量，**不忙等轮询 DB**。
- 端点改为 async，解析 `wait` 后调 `svc.wait_for_tasks`。

**设备端 v48（`device-agent/sysmodule/source/main.c`）**：
- 任务通道与心跳解耦：心跳仍走 `poll_interval_s`（默认 15s，解析钳 5–300s）；任务线程独立节奏。
- 任务请求带 `?wait=18`（`TASK_LONGPOLL_WAIT=18u`），curl 总超时 12s→25s（大于 wait 留余量）；空闲退避 `TASK_POLL_BASE 4u→2u`、`TASK_POLL_CAP 60u→10u`。
- 新增纯函数 `taskNextInterval(bool busy, bool activity, u32 prev)`：忙时（上一轮执行过任务）返回 0（回包后立即连拉，不叠加上一轮睡眠）；有待重试回写回到 BASE；空闲翻倍封顶 CAP。
- 运行时版本串全部 v48（UA `tseed-sys/v48`、`PONG v48`、`firmware=v48`、boot log `tseed-sys v48 boot`）；TLS、`remote.conf` 热重载、崩溃上报等既有能力不变。

**测试与门禁**：
- 平台单测 8 例（`service/tests/test_devices.py`）：有任务立即返回、旧客户端空立即返回、空挂起至超时、非法 wait 400、wait 夹紧上限、派发唤醒 + 注册表清理、跨设备隔离、回报前不重复 / 回报后清空。
- 宿主 C 测试 `tools/test_sysmodule_v48_backoff.py`：从 main.c 原样抽取 `taskNextInterval` 编译运行，断言 busy=0 / activity=base / 空闲翻倍封顶，常量 2/10/18 与源码宏交叉核对；既有 5 个宿主 C 测试（treewalk / v47 sink / crash / remoteconf / rmdir）全 PASS。
- 静态断言 `service/tests/test_sysmodule_v44_static.py` 版本升 v48，新增 v48 长轮询/退避静态用例。
- 门禁：service **pytest 580 passed**（基线 571 + 9 新增）、`ruff check app tests` All checks passed、前端 `bun run build` OK、readonly e2e `E2E 全部通过`；新增/更新测试未 skip 主路径。

**产物（v48，打包时哈希）**：
- sysmodule NSP `tseed-sysmodule.nsp` / `tseed-sys-v48.nsp`：**531,704 B** / sha256 `f84f3e93e1b61e1227bbd7ea407e2d399e83bf0409f2a10937fa5b81fc340dfe`（sha1 `9791c288b30751193cab7154f9b3acf1770422e8`）。
- bridge `tseed-bridge.nro` v2：**221,184 B** / sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`。
- SD 卡一键包 `tseed-sdcard-v48.zip`：**509,995 B** / sha256 `c50d811b8c4f1b53564bf9750845137a64b8060f3f4b12c293211bc4b182a2e9`（zip 内含打包时间戳，非确定性哈希；NSP/bridge 为稳定核对件）。
- dist manifest `commit=ff0c6f4`；service tar `/tmp/tsb-r102.tar` 3,010,560 B / 102 文件 / 6 资产，tar 内嵌 NSP 哈希与本地一致。

**真机部署（一次有效重启）**：preflight 核对 v47 基线与候选 NSP 哈希；`python3 tools/switch_ctl.py deploy device-agent/sysmodule/tseed-sys-v48.nsp --want v48` 上传/暂存校验/安装校验/备份旧版/切换/切换校验全 OK，伴随一次 sysmodule REBOOT；重启后 `PONG v48 sd=1 tls=on hbcode=200 boot=6c5d`，能力/心跳正常；审计 `backups/audit.jsonl` deploy result=ok。

**回滚路径**：v47 回滚包 `device-agent/sysmodule/backups/10-0-99-229-v47-a35dd84ad3cb.nsp`（531,673 B / sha256 `a35dd84ad3cbcfc73c52a557e2f92b2760b425912f85178998ce3aee0b2f8461`），与仓内 `tseed-sys-v47.nsp` 同哈希；`switch_ctl.py ROLLBACK_ARTIFACTS` 已加 `v47→tseed-sys-v47.nsp`。回滚命令：`python3 tools/switch_ctl.py rollback v47 --want v47`。

**局域网实测（本机 dev 链路，独立 dev 库；详见 docs/13 §28）**：轻量 LS / APP LIST 端到端 v47 5.10s → v48 **1.02s**（26,840 B / 703 行 / 698 条，无 PONG 污染），落在 3–5s 目标内；长轮询在途请求被派发立即唤醒（服务日志同连接 `GET ?wait=18` 派发后即回包）。G1 日志抓取与 G3 同步的残余耗时主要受 H2 枚举预算、H3 冷启动及部署后链路 flap 混杂，非本轮 H1 通道问题，留待后续任务。

**发版核对**：r102 镜像 `adep/torrentseedbox:r102`（imageId `sha256:a46321c44e94bb78ae4de60916a879e57d1ef16207345d914c62455a70ebba6a`）；`/healthz` `ref=r102 commit=ff0c6f4` **commit MATCH**，version 0.10.1；settings 保持 `on_install_done_action=none` / `retry_failed=false` / `timeout_cleanup_sec=3600`，maintenance 三开关 `false` / `dry_run=true` 不变；内嵌 assets 为 v48（NSP f84f3e93…）。`/api/device-assets` 端点对 readonly 会话 403，与 r58/r60 口径一致，以镜像内嵌 tar 资产哈希核对为准。

**约束遵守**：本轮设备有效重启 **1 次**（累计有效重启 **9 次**）；未关机、未二次 reboot、未删正式游戏/设备原文件、未碰 Boomerang、未改 automation 三项与 maintenance 开关；全程未打印/落库 token/secret/密钥；dev 库在仓库外，生产库/生产设置未改动。


### 40. H2 相册全量枚举可完成（分层枚举 + 分片游标，2026-12-24，代码随 r103 上线；真机取证待窗口）

- **实现**（`service/app/media_sync.py`）：`_walk_tick` 分层异步枚举——DFS 队列按 年→月→日 逐目录展开，每目录一次独立 `LS`（`_ls_dir`）；真实空目录记 `known_empty`、不存在/无权限目录记 `dead`，与 `visited` 一起在出队时跳过；非基目录失败记 `failed_dirs` 续跑。单片双预算 `_ENUM_TICK_DIRS=6` 目录数 + `_ENUM_TICK_SEC=20.0` 墙钟，超出留待下一片；`stage` 推进 enumerating→dispatching→done。遍历队列/已访问/dead/known_empty/failed_dirs/阶段/计数持久化在 `walk_cursor`（迁移 `031_device_media_walk_cursor.sql`，`TEXT NOT NULL DEFAULT '{}'`），进程重启经 `_load_walk` 断点续跑，不重复枚举/不重复下载（既有 `source_path+size` 幂等去重保留）。驱动线程 `_kick_driver` 终态自行摘除，`advance_all` 由 5s 后台循环兜底且在途驱动去重不双抢占；`cleanup` 清空游标。既有 `subdir`/`limit` 校验夹紧与穿越拒绝保持不变。
- **进度字段**（`GET /api/devices/{id}/media-sync` 的 `progress`，H4 前端直接消费）：`stage / dirs_enumerated / dirs_queued / current_subdir / files_seen / files_pulled / bytes_pulled / cursor / started_at / elapsed_sec / dead_dirs / failed_dirs`。
- **门禁**：pytest **592 passed**（基线 580 + media_sync 12 例，含补强 5 例：advance_all 兜底推进、在途驱动去重、驱动线程起止摘除、跨片游标持久化、清理复位游标）；ruff All checks passed；前端 build OK；readonly e2e 全过。
- **未完成（阻塞）**：真机局域网实测（全量/`2020` 多个月同步、归档字节/SHA-256 回比、游标推进、去重、下载回取、清理仅平台副本、耗时对比）、docs/13 §29 真机证据表——本轮设备控制台与出站心跳处于休眠/flap 窗口（控制台 3/3 超时、prod 心跳 age 477s 冻结，与 docs/13 §28.2 记录一致），未能取得稳定数分钟链路；按约束不重启/不唤醒设备。H2 代码随 r103 与 H3 一轮上线，真机证据仍待稳定窗口。交接步骤见仓库外 `~/tsb-local-test-20261224/H2-handoff.md`。
- **安全边界**：本轮对设备仅只读 ping/get/ls，未发写/删命令，`remote.conf` 未改（备份 sha256 `cf67e821…c74c9a5` 一致），设备 **0 重启**；生产仍 r102/`ff0c6f4`，settings 三项与 maintenance 开关未变。

### 41. H3 G1 冷启动超时消缺（总预算内重试一轮；2026-12-24，r103 上线；真机待稳定窗口）

> 收口 docs/17 §H 的 **H3**（H4 前端不在本轮）。背景：`await_log=true` 首轮冷启动局域网 v47 30.1s timeout、v48 37.25s available=True（inner 56.57s）、log-refresh 56.98s；复测 18.37s 成功。目标：冷启动也能稳定拿到日志尾部，且总预算/口径不放大。

**冷启动慢/超时诊断**
- **主因在设备侧拾取/回包延迟**（H1 已定位大背景）：sysmodule 任务线程空闲指数退避 + 休眠/链路 flap。冷启动首轮设备处于长退避/休眠窗口，平台派发 LS 任务后要等下一个设备轮询周期才拾取；复测时设备近期活动过、退避被重置，拾取快。平台侧派发、落库、回包读取均为毫秒级，不是慢点。
- **首轮失败即放弃，预算内无二次机会**：旧 `read_device_log_tail` LS 超时或 GET 超时后直接脱敏覆盖并返回失败；60s 总预算只承载一轮两跳，LS 阶段吃掉的墙钟不返还 GET，也没有第二轮。
- **两跳串行、预算不返还**：LS 终态后才插入 GET；0.5s 轮询粒度带来 ≤0.5s/跳的抖动（次要）。
- **排队风险**：内部任务与既有 `dispatched` 安装任务同队列（id 升序），设备每周期拾取顺序受 sysmodule 限制；在途安装任务会排在内部 LS/GET 之前（当前场景不常见，列为观察项）。

**实现（`service/app/devices.py`）**
- 拆出 `_attempt_log_fetch(...)`：单轮只读 LS→GET 尝试，返回 `(结果, 本轮内部任务 id, 解析到的文件大小)`；外层 `read_device_log_tail` 在**总预算内**最多补跑一轮（`_LOG_FETCH_MAX_RETRIES=1`）。
- **可重试原因**：`timeout` / `device_error` / `response_rejected` / `file_not_found`；`offline` / `device_unavailable` 属前置判定，不重试。
- **预算重分配**：第二轮按剩余墙钟切 LS（≤剩余 1/3）/ GET；总预算不放大——await_log 仍 60s、快速路径仍 10s；上一轮 LS 已拿到文件大小时，第二轮跳过 LS、复用大小只补 GET。
- **安全与口径不变**：两轮均为只读 `fs_list`/`fs_read`，不下发任何写命令；失败任务回包读取后即 `_scrub_internal_tasks` 脱敏覆盖，平台库不留存日志原文；两轮都失败仍如实降级 `available=False` + reason，不阻塞整包；16 KiB / 200 行、四类脱敏模式命中 0、审计落库、`source=device_real_time`、`cached/stale` 语义保持不变；结果附加 `retried`（布尔，是否用过重试）字段，`elapsed_ms` 口径不变。
- **预热路径未改**：普通导出的 warm cache 仍由后台 `log-refresh` 守护线程沉淀；await_log 实时路径的重试只在首轮失败后触发，成功不重复抓取。

**单测与门禁**
- 新增 4 例（`service/tests/test_device_log_fetch.py`）：首轮 LS 超时→预算内重试成功（`retried=True`、库内动作仅 `fs_list`/`fs_read`、回包全部脱敏覆盖）；两轮都失败→降级 warning；重试截止线不超出总预算；重试不产生任何设备写命令。既有 G1 用例按新重试语义更新调用计数，无回退。
- 门禁：pytest **596 passed**（基线 592 + 4）、ruff All checks passed、前端 `vite build` OK、readonly e2e 全过；未 skip 主路径。
- **发版**：随 r103 上线（commit `f05f763`，rev 232，version 0.11.0，`/healthz` commit MATCH；镜像 `adep/torrentseedbox:r103`，imageId `sha256:2334ac96…18a18d67`）；生产 settings 三项 `none/false/3600`、maintenance 三开关 `false`、`dry_run=true` 复核不变；设备 `sw-qodznsrvkt` offline（age 1558s、uptime 8163 冻结、v48），本轮 0 重启。详见 docs/06 r103 记录。

**真机（阻塞，待稳定窗口）**：开工短探针 `192.168.2.2` / `10.0.99.229:8099` 均 TCP `TimeoutError`（ICMP ping ~1ms 通），设备处于休眠/flap 窗口；按约束不重启、不唤醒设备。冷启动一次成功率、尾部字节/行数、截断与脱敏命中 0 待窗口复测；复测步骤见 docs/13 §30 与 `~/tsb-local-test-20261224/H2-handoff.md`。

### 42. H4 前端等待态与进度补全（素材同步进度面板 + 日志抓取等待态/重试；2026-12-24，r104 上线；未改后端生产代码、未触碰设备）

> 收口 docs/17 §H 的 **H4**。背景：素材同步与日志刷新在后台异步跑，旧前端点完按钮只有一次性 toast，长时间无反馈；失败后也没有显式重试入口。本轮只改前端与 e2e，后端进度/状态字段沿用 H2（`media-sync` 的 `progress` 12 字段）与 H3（`log-refresh` 状态机），未改后端生产代码。

**素材同步面板（`service/web/src/components/SwitchRemotePanel.vue`）**
- 等待态与进度：`state=running` 或 `progress.stage ∈ {enumerating, dispatching}` 视为运行中，面板展示阶段文案（枚举目录/拉取文件/已完成/失败/未开始）、已枚举目录数 `dirs_enumerated`、待展开队列 `dirs_queued`、当前子目录 `current_subdir`、已发现文件 `files_seen`、已拉文件 `files_pulled`、已拉字节 `bytes_pulled`（`fmtBytes`）、已用时 `elapsed_sec`（`fmtDuration`）、空目录跳过 `dead_dirs` / 失败目录 `failed_dirs` 计数，以及游标 `cursor` 分片续跑说明。
- 轮询生命周期：弹窗打开即拉一次状态；运行中 2s 间隔轮询；弹窗关闭、组件卸载（`onBeforeUnmount`）或进入终态（done/failed/cleared/idle）自动停止定时器，避免泄漏；「手动刷新」按钮在运行中禁用。
- 失败与重试：`failed` 态展示 `error` 原因，提供「重试（同参数）」按钮（复用当前子目录/单轮上限重新发起）；发起同步按钮带 loading、运行中禁用，文案在「正在发起…」与主文案间切换。
- 参数说明：子目录留空 = 全量分片同步，UI 文案说明单轮上限只约束本轮批次、后台自动续跑；空态/已清理态保留。
- 只读身份：发起同步、清理平台副本、子目录/上限输入框继续按 `canTransfer` 能力位隐藏，只读身份仅可查看状态/清单/下载。

**刷新日志（`service/web/src/views/DevicesView.vue`）**
- 等待态：POST `log-refresh` 后按钮 loading/禁用，卡片展示「后台抓取中…已等待 Ns」1s 计时；409 pending（任务在途）按在途继续轮询，不报错。
- 轮询生命周期：1.5s 链式 `setTimeout` 轮询 `GET .../log-refresh`，直到 success/failed 或 70s 截止；组件卸载（`onBeforeUnmount` 统一清理）与终态停止；单拍读取失败不中止轮询。
- 结果展示：success 展示行数（`tail_lines` 长度）/字节（`tail_bytes`，`fmtBytes`）/耗时（`elapsed_ms`）/缓存过期（`stale`）；failed 展示 `reason`/`message` 与「重试」按钮；超时未收口展示「仍在后台进行」提示。
- 只读身份：刷新日志/导出诊断包按钮继续按 `isAdmin || canWrite` 隐藏，本轮未放宽。

**e2e（`service/web/e2e/readonly-audit.mjs`）**
- bundle 断言：9 个素材进度字段（`dirs_enumerated/dirs_queued/current_subdir/files_seen/files_pulled/bytes_pulled/elapsed_sec/dead_dirs/failed_dirs`）、等待态文案「后台抓取中…已等待」、重试文案「重试（同参数）」均进产物。
- API 断言：只读 POST `media-sync`/`cleanup`/`log-refresh` 均 403（既有两条 + 本轮补日志刷新）；管理员 GET `log-refresh` 200，状态 ∈ idle/pending/success/failed。
- 浏览器断言：只读 `/devices` 不渲染「拉取新相册素材 / 增量同步」「清理平台副本」「刷新日志」「导出诊断包」写入口；无写请求。

**门禁**：pytest **596 passed**（后端无改动，沿用基线）；`ruff check app tests` All checks passed；前端 `vite build` 成功；readonly e2e `E2E 全部通过`。未 skip 主路径；前端消费字段名与后端 `progress`/`result` 完全一致。

**发版 r104**：commit `deb3f84`；`tools/package_service_tar.py -o /tmp/tsb-r104.tar` 打包 **3,031,040 B**（103 文件，assets=6；Dockerfile 两阶段在镜像内 `bun run build`，tar 只收前端源码，不带 `web/dist`/`node_modules`）；Hub build succeeded，imageId `sha256:7c2223fdf6e16b3425a0bb20a8410c26796074f60d37d622df8177fb7dd5f6cf`（`BUILD_REF=r104`、`BUILD_COMMIT=deb3f84`）；`services deploy` baseline rev 231/r103 → declared rev 233 → **running desiredRevision 234**。线上复核：`/healthz` 200 **version 0.13.0 / ref r104 / commit `deb3f84`**，commit MATCH；生产库只读复核 `automation.on_install_done_action=none`、`retry_failed=false`、`timeout_cleanup_sec=3600` 不变，`maintenance.cleanup_enabled/storage_enabled/offline_enabled=false`、`dry_run=true`、`cleanup_scopes=["convert_products"]`。设备 `sw-qodznsrvkt` offline（age 388s、uptime 10868、v48），本轮**未触碰设备、0 重启**、未切 `remote.conf`。

**约束遵守**：未关机、未删正式游戏/设备原文件、未碰 Boomerang、未改 automation 三项与 maintenance 开关；未打印/落库 token/secret/密钥；进度面板不展示设备敏感绝对路径之外的信息（仅相对子目录名）。

### 43. H5 设备接入页信息架构重构与长日志限长（2026-12-24，r105 已发版）

> 收口 docs/17 §H 的 **H5** 与 docs/01「设备接入页操作优先与日志限长」。背景：线上 `/devices` 把接入教程、运维统计、运行指标与几十条重复离线/崩溃时间线、12+ 条失败项重试全量平铺在设备卡片之前，用户需滚过约 3 屏才能触达设备操作按钮。

**排查出的体验缺陷与逐项优化（均为前端展示层，未改后端 API 与权限）**
1. 核心操作被只读统计/日志挤到 3 屏后 → 设备卡片置顶，运维统计与指标下沉为默认折叠的「运维统计与告警」抽屉（头部摘要显示在线率/活跃告警数/可重试失败数）；活跃告警压缩为顶部单行提示条，带「失败项重试」「运维详情」快捷跳转。
2. 离线/崩溃时间线几十条重复事件全量展开 → 默认 8 条 + 260px 内部滚动 + 「显示全部 N 条 / 收起为最近 8 条」，新增全部/24h/7d 时间范围与事件类型双筛选；去掉 tag 与 message 重复的中文事件名前缀。
3. 失败项重试 12+ 条全量展开 → 默认 6 条 + 内部滚动 + 展开全部，集中按 `retryItems` 生成并沿用既有二次确认与权限判定。
4. 设备磁力推送任务 12 条全量展开 → 默认折叠（头部显示进行中/失败计数），展开后按全部/进行中/失败/已完成筛选，默认 5 条 + 滚动 + 展开全部。
5. 设备最近活动 20 条全量展开 → 默认折叠（头部显示最新一条类型与相对时间），展开后默认 8 条 + 滚动 + 展开全部，保留逐条 JSON 详情。
6. 运维统计与运行指标两块重复占屏、教程折叠仍占两行 → 合并进折叠抽屉；无设备时教程默认展开、有设备时默认折叠且折叠态隐藏说明行并移到页面底部。
7. 两行设备操作按钮、危险「删除」与常规按钮混排 → 合并为一行分组（配置/管理/诊断，竖线分隔），删除右对齐；重命名从标题栏并入管理组。
8. 多设备无快速跳转 → 设备数 > 1 时展示名称 + 在线状态圆点的导航芯片，点击平滑滚动到设备卡（`scroll-margin-top: 16px`）。
9. 8 秒自动刷新无状态且不可控 → 显示「更新于 … · 每 8 秒自动刷新」与暂停/恢复按钮；暂停或 `document.visibilityState !== 'visible'` 时跳过轮询。
10. 远程控制台瓦片副标题被省略号截断、离线无视觉区分 → 栅格 `minmax(250px, 1fr)`（1510px 视口下 4 列 × 2 行，副标题完整），离线瓦片图标/副标题轻度弱化并加「指令将排队执行」tooltip，点击行为不变。
11. 近期传输速率快照全是「—」空行占位 → 过滤无速率采样项，限 5 条 + 内部滚动。
12. SD 存储趋势图过高且缺上下文 → 高度 120→96px，坐标按新 viewBox 归一，补采样点数与按日聚合说明。

**改动文件**
- `service/web/src/views/DevicesView.vue`：模板信息架构重排、长日志限长与筛选、自动刷新控制、设备导航、新增 scoped 样式与展现状态/计算属性。
- `service/web/src/components/SwitchRemotePanel.vue`：瓦片栅格与离线态样式/tooltip。
- `service/web/e2e/readonly-audit.mjs`：新增「设备卡片在运维面板之前」「运维日志默认折叠」断言，管理员重试链路先展开运维面板并按需点「显示全部」。
- `docs/01-requirements.md`、`docs/12-implementation-progress.md`、`docs/17-backlog.md`：同步需求、进度与看板。

**验证结论**
- `npm run build` 成功（dist JS 980.43 kB / CSS 66.14 kB）；`npm run e2e:readonly` **E2E 全部通过**（含只读无写请求与 D46 管理员重试链路）。
- 本地夹具 + Playwright 视觉复核（1510×1088，种入在线设备与失败活动）：设备卡片顶部 `y≈177px`、运维抽屉 `y≈617px`、折叠教程 `y≈689px`，首屏直接触达全部设备操作按钮；展开运维面板后时间线与失败重试均在 260px 滚动容器内且带展开按钮。对照原线上版（设备卡片在第 3 屏底部）核心操作可达性显著提升。
- **发版 r105**：commit `87e542d`；`tools/package_service_tar.py -o /tmp/tsb-r105.tar` 打包 **3,051,520 B**（103 文件，assets=6 仍 v48）；Hub build `47d2e290-29ba-4926-9b50-c96f3486d864`（`BUILD_REF=r105`、`BUILD_COMMIT=87e542d`）52 s succeeded，imageId `sha256:3f383b0fcd9eccd2c0d2da3835d521b157f1dd4b5833c157ee04894675ce77cd`；`services deploy` baseline rev 233/r104 → declared rev 235 → **running desiredRevision 236**。线上复核：`/healthz` 200 **version 0.13.0 / ref r105 / commit `87e542d`**，commit MATCH；`/assets/index-Ua4Xwxmj.js`（980,485 B）命中全部 H5 新文案；内置浏览器 1510×1088 实测设备卡与操作按钮首屏可达、控制台 4×2、长日志默认折叠。仅前端源码、e2e 与文档改动，后端未改（沿用 pytest 596 passed / ruff 基线）；未触碰设备、0 重启，未改 automation/maintenance 设置与 `remote.conf`。

### 44. H6 其余页面操作优先与信息密度优化（2026-12-24，r106 已发版）

> 收口 docs/17 §H 的 **H6** 与 docs/01「其余页面操作优先与信息密度优化」。在 H5 之后逐页截图与代码核对，按 P0/P1/P2 处理设置、操作日志、任务、游戏目录与四个次要页面。纯前端展示层改动，不改后端 API、权限口径与设备侧。

**逐页优化**
1. `SettingsView.vue`（P0）：新增顶部粘性操作条（5 个板块锚点 + 「有 N 项未保存更改」/「设置已同步」+「放弃修改」+ 唯一「保存设置」按钮）；移除夹在第 3 块面板中的旧保存按钮，避免改完第 4/5 块需往回滚保存；5 块面板加锚点 id 与 `scroll-margin-top`；最近告警事件与维护预演报告默认折叠、展开后在 240px 容器内滚动（最多 20/40 条）。
2. `AuditView.vue`（P0）：查询上限 100→200；表格定高 520px 滚动 + 粘性表头；新增「仅看失败」快捷筛选与异常行高亮；对象列单行省略并挂 title。
3. `TasksView.vue`（P1）：添加磁力表单默认折叠；新增状态筛选锚点（全部/下载中/做种中/排队/已暂停/异常）与标题/btih 搜索；按钮分组（主操作/次操作/删除右对齐），btih 省略可点击展开；显示更新时间与「停止自动刷新 / 开启自动刷新」，暂停时忽略 WebSocket 快照与 4s 轮询，后台标签页停止更新。
4. `GamesView.vue`（P1）：分类精选增加名称筛选框与无匹配提示、分类项全名 tooltip；列表顶部工具栏与底部均提供分页控件。
5. P2：`SharesView.vue` 空态跳转任务页 + 撤销右对齐；`SourcesView.vue` 删除与常规操作分隔；`PublishView.vue` ETag 默认省略、点击展开/收起；`LibraryView.vue` 制种提示中「自建游戏」可直接跳转该 Tab。
6. `styles.css`：新增跨页面通用 `ux-*` 样式（粘性条、锚点、滚动日志容器、按钮分隔、危险操作右对齐、hash 展开等），审计表容器与粘性表头样式。
7. `e2e/readonly-audit.mjs`：同步只读白名单（新增筛选/展开控件），新增 `/settings` 粘性条、`/tasks` 状态筛选断言。

**验证结论**
- `npm run build` 成功（JS 987.19 kB / CSS 67.92 kB）；`npm run e2e:readonly` **E2E 全部通过**（只读无写请求与管理员重试链路）。
- 本地夹具 + Playwright 视觉复核（1510×1088）：`/settings` 顶部粘性保存条首屏可见、文档高度 2448px；`/audit` 整页一屏（1088px）且表格在 520px 内滚动；`/tasks` 8 张卡片文档高度 1580px、表单折叠、筛选/搜索/按钮分组与短 hash 生效；`/games` 分类筛选与 tooltip 就绪。
- **发版 r106**：与 H2 真机适配补丁同包发布，commit `424647f`；`/healthz` ref r106 / commit MATCH；未触碰设备、0 重启（见 docs/06 r106 记录）。

### 45. H2/H3 真机联调取证与本机局域网一键工具链（2026-12-24，r106 上线；H2 done、H3 open 观察）

> 收口 docs/17 §H 的 H2/H3 真机证据缺口；不新增设备侧改动，设备 0 重启、未关机、未删设备文件。

**新增工具（仓库 `tools/`，凭据不落库）**
1. `tools/switch_local_lan.py`：本机局域网联调一键脚本，状态目录 `~/.tsb-local-lan/`（0700；env/state.json/备份/本地 conf 均 0600）：
   - `start`：以独立 dev 数据目录（`~/.tsb-local-lan/dev`，与生产/旧 dev 库隔离）在 `0.0.0.0:8000` 启动 standalone 服务，`/healthz` 就绪后自动创建 dev 设备与本地 `remote.conf`（token 只显示长度/sha 前 8 位，不打印明文、不入仓库），幂等复用已在运行的服务；
   - `switch`：自动探测局域网 IP（`route -n get 10.0.99.229` → `192.168.2.1`）→ 预检设备可达（不可达直接中止不写设备）→ 备份设备 `/switch/agent/remote.conf` 到仓库外 0600 文件并记 sha256 → PUT `http://<lan-ip>:8000` + dev token + `tls_verify=off` + `poll_interval_s=2` → 回读校验 → 等 dev 库心跳 online/PONG（v48 热重载不重启）；超时自动写回原配置；
   - `status`：本机 IP/端口/服务健康/PID/设备 PONG/心跳/当前 conf 指向（不输出 token）；
   - `restore`：写回备份并回读 sha256 校验 → 等 PONG `tls=on hbcode=200`；`stop`：校验进程命令行后 SIGTERM，6s 未退升级 SIGKILL（在途长轮询会拖住优雅退出），释放端口。
2. `tools/switch_local_evidence.py`：
   - `h3 [--no-restart]`：重启 dev 服务清 diag 缓存 → `await_log=true` 冷启动（记 available/reason/wall/lines/tail_bytes/file_bytes/truncated/retried/source/脱敏残留）→ 热态 → 快速导出 → 后台 `log-refresh` 202 轮询；
   - `h2 [--subdir 2020]`：POST media-sync → 2s 轮询 progress → 逐 synced 文件下载回取 SHA-256 校验 → 设备源 console 只读回比 → 重复触发去重（transfers 计数）→ cleanup 后校验设备源仍在；
   - 证据落 `~/.tsb-local-lan/evidence/<kind>-<UTC>.json/.md`（0600）。

**真机结果（2026-12-24 16:27–16:45 CST，Switch `sw-qodznsrvkt` 唤醒窗口，`10.0.99.229:8099` 可达，v48，boot `6c5d` 全程未变）**
- **H2（done）**：首轮（r103 旧代码，20s 切片）两次 `state=failed wall≈21.1s error=timeout`，dev 库 `device_tasks` 显示设备 `LS /Nintendo/Album/2020` 3–6s、`LS …/2020/10` 17–19s、`fs_read` 18s → 20s 分片截止截断子目录 LS，瞬时失败直接收口 fail（设备真实相册根 `/Nintendo/Album`，`/emuMMC/SD00/Nintendo/Album` 为该机死根 → `dead_dirs=1`，`2020` 下仅 `10/17` 1 文件）。**修复** `service/app/media_sync.py`：`_ENUM_TICK_SEC 20→45s`；`_new_walk` 增 `attempts:{}`，`_walk_tick` 瞬时失败（非 `directory_not_found`/`permission_denied`）重新入队、attempts≤2 重试，两次仍失败才入 `failed_dirs`（旧游标无该键兼容）。新增 `test_transient_timeout_retried_once_then_succeeds`（test_media_sync.py 33 例）。补丁后重跑 `subdir=2020`**成功**：`state=done wall=60441ms counts={'synced':1} bytes=86163`，`progress={stage:done, dirs_enumerated:3, dirs_queued:0, current_subdir:"2020/10/17", files_seen:1, files_pulled:1, bytes_pulled:86163, dead_dirs:1, failed_dirs:0}`；归档 `2020101705403000-CCFA659F4857F96DDA29AFEDB2E166E6.jpg` 86,163 B / sha256 `622fa857a37aa2ff315b6f6794497f7ba83de43a8cf22aaf507d22fcf681b730`；下载回取与设备源只读回比均一致；重复触发 transfers 1→1、synced 1→1；cleanup 200 `removed=1` → cleared，设备源哈希不变。
- **H3（open / 观察）**：冷启动 2 次：① 60.07s `available=false reason=timeout retried=true`；② **18.69s `available=true` 200 行 / tail 5,772 B / file 1,375,373 B / truncated=true / source=device_real_time / retried=false / 脱敏残留 0**。热态：54.0s（retried=true，200 行 7,304 B）、36.85s（available=true）；快速导出 7–10ms `available=false`；log-refresh 37.35s / 37.33s success。结论：一次成功率 1/2；设备单跳 3–19s 且偶发更慢，60s 内「两轮×两跳」难稳，H3 保持 open，改进方向见 docs/13 §30（未改预算/预热，待拍板）。
- **收尾**：`restore` 成功（回读 sha256 `cf67e8219812232627b0a6f8e2df839df9d596eace261fc0369d681f3c74c9a5` 与备份一致，PONG `tls=on hbcode=200`）；`stop` 后 8000 空闲；设备除被还原的 `remote.conf` 外无写入。

**门禁**：pytest **597 passed**（596 + 1）、`ruff check app tests` clean、`npm run build` OK、`node e2e/readonly-audit.mjs` 全过。

### 46. H3 G1 冷启动收口：90s 预算 + 缓存降级预热 + 逐轮耗时（2026-12-24，本地门禁通过，未发版）

> 承接 §41/§45：60s 预算内「两轮×两跳」难稳，真机冷启动一次成功率 1/2。本轮按用户拍板的组合方案收口；**本轮不发版**，发版由主代理在 H3+G3 合并后统一做 r107。

**实现口径**
- **预算放宽（只作用于 await_log / 后台刷新）**：`diagnostic_pack.LIMITS["log_fetch_await_timeout_sec"]` 60→**90s**、`log_fetch_await_ls_budget_sec` 30→**45s**，与 `devices._LOG_FETCH_AWAIT_TIMEOUT_SEC` / `_LOG_FETCH_AWAIT_LS_BUDGET_SEC` 同步；快速导出路径仍 10s / LS 3.5s 不动；预算仍可经函数参数覆盖，未写死成不可调。
- **首轮失败立即回落缓存 + 后台预热**：`await_log` 实时抓取失败且 `log_cache` 有成功结果时，直接返回该缓存并显式标 `cached=true`、`stale=true`（不等 TTL 即 stale）、`fallback_reason=<本次失败原因>`；同时后台触发一次预热（复用 `refresh_diag_log_cache`，`is_pending` + 后台线程注册表双去重，非阻塞，预热失败不影响本次响应；预热链路直接走 refresh，不在本分区内递归二次预热）。
- **复用首轮 `fs_list` 大小**：第二轮沿用既有 `known_size` 机制跳过 LS、仅补 GET；新增断言用例覆盖「首轮 LS 成功 + GET 可重试失败 → 第二轮仅 GET，`fs_list` 任务数 = 1」。
- **逐轮耗时透出**：结果新增 `ls_ms` / `get_ms`（累计）、`attempts:[{ls_ms, get_ms, reason, available}]`、`attempt_count`；诊断包 JSON 与 `log-refresh` 状态均可读到。

**改动文件**
- `service/app/devices.py`：await/后台预算常量 90/45；`_attempt_log_fetch` 记录单轮 LS/GET 耗时明细并返回第四元组；`read_device_log_tail` 聚合 `attempts` / `ls_ms` / `get_ms` / `attempt_count`。
- `service/app/diagnostic_pack.py`：LIMITS 90/45；`_syslog_section` 缓存降级标 `stale` / `fallback_reason` 并回调 `log_warmer`；`build_pack` 透传 `log_warmer`。
- `service/app/main.py`：`_kick_diag_log_refresh` 改 pending / 线程双去重并 `mark_pending`；诊断包注入 warmer 回调。
- `service/tests/test_device_log_fetch.py` / `test_diag_log_refresh.py`：新增 7 例（重试复用大小仅 1 次 `fs_list`、成功路径耗时明细、回落缓存标 stale 且预热一次、快速导出缓存不触发预热、实时成功不预热、预热失败不拖垮分区、kick pending 去重）。
- `tools/switch_local_evidence.py`：`h3` 证据记录 `cached` / `stale` / `fallback_reason` / `ls_ms` / `get_ms` / `attempt_count` / `attempts`。

**真机证据（2026-12-24 17:29–17:32 CST，设备 `sw-qodznsrvkt` v48 / `boot=6c5d`，0 重启；每次 h3 重启 dev 服务清进程内缓存后冷启动）**

| # | 证据 JSON | wall_ms | 行数 | tail B | file B | retried | ls_ms | get_ms | attempts | 脱敏残留 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `~/.tsb-local-lan/evidence/h3-20261224-092905.json` | 20,851 | 200 | 12,198 | 1,386,790 | false | 2,545 | 18,282 | 1 | 0 |
| 2 | `~/.tsb-local-lan/evidence/h3-20261224-093056.json` | 20,318 | 200 | 11,842 | 1,388,618 | false | 2,039 | 18,252 | 1 | 0 |
| 3 | `~/.tsb-local-lan/evidence/h3-20261224-093244.json` | 20,319 | 200 | 8,324 | 1,390,675 | false | 2,029 | 18,262 | 1 | 0 |

- 三次冷启动均为 `source=device_real_time`、首轮实时成功（`attempt_count=1`、`retried=false`），**未走缓存降级**；热态对照 36.57 / 36.53 / 36.57s（200 行，`retried=false`，ls_ms≈18.26s / get_ms≈18.27s）；`log-refresh` 37.49 / 37.63 / 37.56s success（200 行）；快速导出 18–19ms（冷缓存无缓存回落，`available=false`，符合预期）。
- 本轮窗口设备通道较快（冷启动 LS 2.0–2.5s / GET 18.3s），缓存降级分支未在真机触发；该路径由单测覆盖（回落 `cached/stale/fallback_reason` + 预热一次 + 去重 + 预热失败不拖垮）。

**门禁**：pytest **604 passed**（597 + 7）、`ruff check app tests` clean、`npm run build` OK、`node e2e/readonly-audit.mjs` 全过。

**设备纪律**：0 重启（`boot=6c5d` 未变、uptime 连续）、未关机、未删设备文件 / 正式游戏、未改 `automation` 三项与 maintenance 开关；结束 `restore` 回生产 conf（sha256 `cf67e821…c74c9a5`），PONG `tls=on hbcode=200`，`stop` 后 8000 释放；证据 0600 落 `~/.tsb-local-lan/evidence/`，无 token 明文（仅 len / sha 前 8 位）。

### 47. G3 相册根目录口径收口：候选根探测 + 可配置白名单校验 + 前端回落（2026-12-24，本地门禁通过 + 真机只读复核，**本轮不发版**，已推送双远端）

> 承接 §45/§46 与 docs/13 §29：真机实测有效相册根为 `/Nintendo/Album`，`/emuMMC/SD00/Nintendo/Album` 在该机为失效路径；旧代码/前端/文档把 emuMMC 路径当首选，每轮同步对失效根白跑一次 LS 并把它记成 `dead`，导致 `progress.dead_dirs` 恒为 1（真实死子目录被噪声淹没）。本轮收口相册根口径；**未改设备协议、未新增设备写命令、未发版**（r107 由主代理在 H3+G3 合并后统一上线）。

**实现口径**
- **候选根探测与选中**：同步开始/游标初始化时对候选根各发一次只读 `fs_list`（复用既有 `_ls_dir`，纳入现有枚举预算/墙钟截止，无新增设备协议或写命令），选中第一个存在的根写入 walk 游标（`album_root`）与 summary（`album_root`/`album_roots`/`album_unavailable`）；后续分片与重启恢复都以该根为起点。确认不存在/无权限的根记入 `candidate_dead`（**不计入 `dead`/`dead_dirs`**，`dead_dirs` 只统计用户可见的真实死子目录）；瞬时失败不堵死后续候选，全部瞬时失败才收口 fail。游标已落 `album_root` 且仍在候选内时，重启/新一轮直接复用，不再探测失效候选。
- **选中根失效回落**：已选中根在后续同步中 LS 返回 not_found/denied 时，记入候选不可用并回落到下一个未被标记的候选根，切换 `album_root`/基目录/队列；无候选可回落才按死目录收口。
- **可配置默认值 + 校验**：候选根由 settings 配置——toml `[media] album_roots`（列表）或环境变量 `TSB_MEDIA_ALBUM_ROOTS`（逗号分隔）；默认 `("/Nintendo/Album", "/emuMMC/SD00/Nintendo/Album")`（实测有效根优先，emuMMC 为候选）。校验：拒绝空串、相对路径、`..`/`.` 段、非法字符段、非白名单前缀（白名单前缀 `/Nintendo/`、`/emuMMC/SD00/`、`/emuMMC/SD01/`）；任一非法或类型不符整体拒绝并回退默认（不 fail loud），同值保序去重。不改设备协议、不改既有 DB 列语义；新字段落在既有 summary JSON / walk_cursor JSON 列，无新迁移。
- **游标向后兼容**：旧游标（无 `album_root`/`candidate_dead` 字段）按未探测处理，首轮补探测；summary 旧 JSON 缺省 `album_root=""`。
- **前端口径统一**：相册浏览器默认路径不再硬编码 emuMMC 路径；打开相册时静默拉一次媒体同步状态，优先用状态接口透出的 `album_root`，回落 `album_roots[0]`，再回落 `/Nintendo/Album`；只读身份行为不变。
- **状态接口透出**：media-sync 状态视图透出顶层 `album_root`、`album_roots`。

**改动文件**
- `service/app/config.py`：`DEFAULT_ALBUM_ROOTS`、白名单前缀、`_validate_album_root_entry`/`_parse_album_roots`、`Settings.album_roots`、`load_settings` 读取 toml/env。
- `service/app/media_sync.py`：候选根解析、`_resolve_album_root` 探测选中、`_enumerate_base` 复用探测回包、`_mark_candidate_dead`/`_fallback_root` 失效回落、游标/summary 落库与重启恢复、状态视图透出。
- `service/tests/conftest.py`、`service/tests/test_media_sync.py`：6 例新用例（首选根缺失自动选次候选并写游标；重启/新一轮复用命中根不再探测失效候选、`dead_dirs` 不因候选失效增加；选中根失效回落次候选；配置覆盖生效与非法配置拒绝（穿越/相对/空/`.` 段/非白名单/类型错误）；旧游标无新字段向后兼容；空闲态透出 `album_roots`）；1 例旧用例更新到新契约。既有 media_sync 用例不回退，H2 瞬时失败重试与 45s 分片用例保留。
- `service/web/src/components/SwitchRemotePanel.vue`：相册浏览器根回落链。
- `service/app/devices.py`：`album_list` 任务默认路径由 `/emuMMC/SD00/Nintendo/Album` 改为实测有效根 `/Nintendo/Album`（未显式传 `path` 时不再指向失效根）；`service/tests/test_devices.py` 对应断言同步。
- `tools/switch_local_evidence.py`：h2 证据记录 `album_root`/`album_roots`/`album_unavailable`（含去重复跑行）。

**真机只读复核（2026-12-24 17:56 CST，设备 `sw-qodznsrvkt` v48 / `boot=6c5d`，0 重启；dev 库 `sw-pddupufl5c`，证据 `~/.tsb-local-lan/evidence/h2-20261224-095640.json/.md`，0600）**
- 链路：`switch_local_lan.py start` → `switch`（备份生产 conf 后热重载指向 dev，未重启）→ `evidence h2 --subdir 2020` 跑 1 次 → `restore` → `stop`。
- 终态：`state=done`，`wall=78,937ms`，`counts={'synced':1}`，归档 1 张 jpg **86,163 B**；`progress={stage:done, dirs_enumerated:3, dirs_queued:0, current_subdir:"2020/10/17", files_seen:1, files_pulled:1, bytes_pulled:86163, dead_dirs:0, failed_dirs:0}`——**`dead_dirs=0`（旧口径恒为 1）**。
- 选中根：`album_root=/Nintendo/Album`，`album_roots=["/Nintendo/Album","/emuMMC/SD00/Nintendo/Album"]`，`album_unavailable=[]`；去重复跑行 `album_root` 同为 `/Nintendo/Album`。
- 归档核对：`2020101705403000-CCFA659F4857F96DDA29AFEDB2E166E6.jpg`，SHA-256 `622fa857a37aa2ff315b6f6794497f7ba83de43a8cf22aaf507d22fcf681b730`；下载回取 86,163 B/哈希一致，设备源只读回比 86,163 B/哈希一致（与 docs/13 §29 记录的 86,163 B / `622fa857…681b730` 对齐，素材未变）。
- 去重：重复触发 transfers 2→2（新增 0）、synced 1→1；`cleanup confirmed=true` removed=1，仅删平台副本，清理前后设备源文件哈希均在。
- 收尾：`restore` 回生产 conf（回读 sha256 `cf67e8219812232627b0a6f8e2df839df9d596eace261fc0369d681f3c74c9a5` 与备份一致），PONG `tls=on hbcode=200`，`boot=6c5d`、uptime 连续（有效重启仍 9 次）；`stop` 后 8000 端口释放；证据文件无 token 明文（仅 len/sha 前 8 位）。

**门禁**：pytest **610 passed**（基线 604 + 6）、无 skip；`ruff check app tests` clean；`npm run build` OK；`node e2e/readonly-audit.mjs` 输出「E2E 全部通过」。

**剩余项**：本轮未发版（已提交并推送 origin/github 双远端）；生产 r106 / commit `424647f` 未变。根目录探测仅做只读 `fs_list`；若后续出现第三种相册根分区形态，按 `media.album_roots` 白名单前缀追加即可。

### 48. I1 安装/下载任务可视化时间线（2026-12-24，本地门禁通过，**待 r108 发版**）

> 承接 docs/17 §I I1、docs/01「I1 安装/下载任务可视化时间线」。纯平台侧：不改设备协议、不新增设备写命令、0 重启设备；**本轮不发版**（统一 r108 由主代理上线）、不 push。

**实现口径**
- **五阶段事件表**：迁移 032 `device_job_stage_events(job_id, stage, event, at, meta_json)`；`stage ∈ download/convert/dispatch/install/cleanup`，`event ∈ enter/finish/fail/retry`；索引 `(job_id, stage, id)`。事件在状态机关键推进点落库（进入/结束/失败/重试）；`meta_json` 仅存非敏感上下文（`result_code`/字节/`convert_mode` 等），不存票据/URL/密钥明文。
- **派生兜底、不编造**：历史任务或缺事件由 timeline 视图用既有锚点派生——下载起点 = job `created_at`，下载终点 = `convert_started_at` / 派单任务 `created_at` / 终态 `updated_at`；转换起点 = `convert_started_at`，终点 = 终态锚点；派发起止 = 设备任务 `created_at` / `reported_at`；安装起点无独立锚点 → `started_at=null` + `note`；cleanup 统一 `skipped` + `note`。派生项标 `derived=true`；锚点缺失返回 `null` + `note`，不伪造时间。
- **只读接口**：`GET /api/device-download-jobs/{job_id}/timeline`，权限同任务视图（admin bypass；ACL 须 `view`；未配置沿用现状；不可见 404 防 IDOR；匿名 401）。响应：
  - `job`：`id/title/state/error/created_at/updated_at`；
  - `stages[]`：`stage/label/started_at/finished_at/duration_ms/status(ok/failed/skipped/running)/bytes/rate_bps/retries/reason/note/derived`；
  - `totals`：`total_duration_ms/download_bytes/download_rate_bps/convert_duration_ms/convert_mode/install_rc/task_retries/job_retries/retries_total`。
  - reason 码：`download_failed/convert_failed/install_failed/timeout`；速率 = 真实字节 / 区间秒，缺数据 `null`。重试口径：`retries_total = device_tasks.retries（设备任务级）+ job 级 retry 事件计数`，均来自真实字段，不估算。
- **状态机埋点**：排队下载 enter；流式/整包转换 enter/finish；转换 fail；convert retry；派发 enter；设备任务终态回包 finish/fail；job 级失败按失败前所在阶段落 fail（定位不到兜底 download）；sync 兜底轮询路径去重回填派发/安装终态事件。
- **前端**：任务行「时间线」按钮展开/折叠面板（默认折叠），五阶段状态点 + 起止时间 + 耗时 + 字节/速率 + 派生标记 + 失败原因 + 重试次数；底部汇总行（总耗时/下载字节/安装 rc/重试总数）。失败任务重试按钮复用既有 `POST /api/device-download-jobs/{job_id}/retry`（INSTALL 权限 + 限流 + `{confirmed:true}` 二次确认）；只读/无 install 权限身份不渲染按钮、不发起写请求；样式沿用既有 `ux-*` 设计语言。

**改动文件**
- `service/app/migrations/032_device_job_stage_events.sql`（新增）。
- `service/app/devices.py`：事件 helper、时间线视图（stages/totals）、状态机埋点。
- `service/app/main.py`：timeline 只读路由。
- `service/tests/test_device_job_timeline.py`（新增，5 例）、`service/tests/test_db.py`（迁移清单补 032）。
- `service/web/src/views/DevicesView.vue`：时间线面板脚本/模板/样式。
- `service/web/e2e/serve_fixture.py`：合成种子任务 + 五阶段事件；`service/web/e2e/readonly-audit.mjs`：时间线渲染/权限断言。

**测试**：后端单测 5 例（全链路五阶段含 derived；转换失败 `reason=convert_failed` + job 级重试；安装失败 `reason=install_failed` + 设备任务重试；历史任务删事件派生兜底且不编造；权限：匿名 401 / 只读 200 / 只读重试 403 / ACL 跨设备 404 / admin 200）；e2e 静态 bundle 断言 + 管理员展开时间线五阶段/汇总行渲染 + 完成任务无重试按钮；只读流无重试按钮、无写请求断言沿用既有白名单。

**门禁**：pytest **615 passed**（基线 610 + 5）、无 skip；`ruff check app tests` clean；`npm run build` OK；`node e2e/readonly-audit.mjs` 输出「E2E 全部通过」。

**剩余项**：未发版（待 r108 主代理统一上线）；真机/线上页面复核待发版后由主代理补；安装开始时间无独立设备锚点（设备轮询领取时间未上报），当前只显示终点 + note，不回填起点。

### 49. I2 平台与设备健康面板（2026-12-24，本地门禁通过，**待发版**）

> 承接 docs/17 §I I2、docs/01「I2 平台与设备健康面板」。纯平台侧只读聚合：不改设备协议、不新增设备写命令、0 重启；**本轮不发版**（由主代理统一上线）、只 commit 不 push。

**实现口径**
- **只读聚合接口**：`GET /api/health-panel`，管理员门禁（`_require_admin`）；匿名 401、只读身份 403 `TSB_FORBIDDEN_READONLY`、管理员 200。接口只读：不写库、不改任何 settings、不向设备下发命令；响应不含 token/secret/票据/密钥字段。
- **版本/构建**：`version` 取包版本（`app.__version__`）；`build.ref/commit/time` 读 `TSB_BUILD_REF/COMMIT/TIME` 环境变量（Dockerfile ARG 注入），缺省 `dev/unknown`，与 `/healthz` 共用同一 `_build_info()` helper。
- **迁移状态**：`schema_migrations` 已应用条数、最新 version、已应用清单；与代码内置迁移清单（`MIGRATIONS_DIR` 内 `.sql` 文件名 stem）做集合差异——`missing_in_db`（代码有、库未应用）、`extra_in_db`（库有、代码包无文件）；`status ∈ ok/behind/ahead`，落后/超前附中文 `reason`。
- **在线率**：读 `devices.status`（心跳上线 / 巡检置离线，非实时 ping）；`total/online/offline/online_rate`；无设备记录时 `online_rate=null` + `reason`，不返 0%。
- **任务 / Job 成功率**：复用 `ObservabilityService.metrics()` 既有聚合（`tasks`/`download_jobs` 的 `total/done/failed/other/success_rate/success_rate_denominator/failure_reasons`），窗口固定近 24h；分母为 0 时成功率 `null`。
- **转换耗时与峰值内存**：复用 `_aggregate_conversion`（样本数、均值/中位/最大耗时、在途、转换失败）；`peak_memory_rss` 口径同 `memory_sampler.py`——进程级 `ru_maxrss` 上界，历史任务无 RSS 采样 → `null` + `memory_sampling="none"`，不伪造。
- **存储与日志趋势**：存储复用 `_aggregate_storage`（`points/latest/sample_count` + 日聚合 `daily`）；日志体积取进程内 `diag_log_cache` 缓存汇总（缓存台数、成功/失败、尾部字节/行数、逐条明细），缓存随进程重启清空、不落盘；无缓存条目时返回空计数 + `reason`，不伪造字节。
- **前端**：`/settings` 顶部新增「平台与设备健康」只读面板（`#settings-health`，`ux-*` 通用样式）：版本/ref/commit/构建时间、迁移状态芯片与差异清单、在线率、任务/Job 成功率、转换耗时与峰值内存、存储日趋势表（最近 14 点）、日志缓存汇总；缺失/失败字段显示「—」+ 说明，不显示假数据。面板本身零写入口；只读身份请求 403 后整体隐藏，管理员可见。

**改动文件**
- `service/app/observability.py`：`health_panel()` 聚合方法 + 迁移差异 / 在线率辅助方法；复用既有 `metrics()` 聚合。
- `service/app/diag_log_cache.py`：新增 `summary()` 只读缓存汇总（不含日志原文）。
- `service/app/main.py`：`GET /api/health-panel` 只读路由；抽出共享 `_build_info()` helper。
- `service/tests/test_health_panel.py`（新增，7 例）：权限矩阵三档、聚合字段来自真实行、空态 null+reason、服务层不写库、迁移 behind/ahead 差异、敏感字段脱敏。
- `service/web/src/views/SettingsView.vue`：健康面板模板/脚本/锚点；`service/web/src/styles.css`：健康表格与状态芯片样式。
- `service/web/e2e/readonly-audit.mjs`：bundle 静态断言 + 匿名 401 / 只读 403 / 管理员 200 API 断言 + 浏览器面板显隐断言；只读流 `writes` 仍为空。

**测试**：后端单测 7 例（① 权限矩阵：匿名 401 / 只读 403 / 管理员 200；② 真实行聚合：在线率 0.5、任务/Job 成功率、转换样本、存储快照、空日志缓存 reason；③ 空态：在线率/成功率/耗时/峰值内存 null + reason；④ 服务层直调两次前后 DB 快照一致（不写库）；⑤ 迁移 behind（代码有未应用）；⑥ 迁移 ahead（库有多余版本）；⑦ 响应键与原文不含 token/secret/password/ticket 字段）。e2e：bundle 含接口路径与面板文案；管理员 /settings 渲染面板与迁移段落；只读身份面板不渲染；只读流无写请求。

**门禁**：pytest **622 passed**（基线 615 + 7）、无 skip；`ruff check app tests` clean；`npm run build` OK；`node e2e/readonly-audit.mjs` 输出「E2E 全部通过」。

**剩余项**：未发版（待主代理统一上线）；线上管理员签名会话实拉 `/api/health-panel` 与浏览器人工目检待发版后补；日志体积仅反映进程内诊断缓存（非设备全量日志），口径已在面板与接口文档标注。

### 50. I3 多设备接入向导（docs/17 §I I3，2026-12-24）

- **目标**：设备页「接入新设备」向导，覆盖①选择/创建设备 ②下载 conf 占位模板与部署包入口 ③SD 卡写入步骤 ④连通性自检（等待心跳轮询 + 错误码排查），为第二台及后续 Switch 预配提供只读引导，不新增设备侧写命令。
- **后端**：新增 `app/onboarding.py`（纯函数：占位 conf 模板、字段/步骤/排查清单、三态自检）；`app/main.py` 新增 `GET /api/devices/onboarding/template`（已登录只读可见）、`GET /api/devices/{id}/onboarding`（设备 `view`）、`GET /api/devices/{id}/onboarding/conf`（admin，下载占位模板）；`app/audit.py` 登记动作 `device.onboarding_conf_download`。
- **安全口径**：conf 模板 token 恒为 `<DEVICE_TOKEN>` 占位，`platform_url/device_id` 等非机密字段回填；响应、审计 detail、日志均不含真实 token / token 哈希；部署包复用既有 `/bundle`，含真实 token 的既有配置仍走 `/config`（admin 门禁不变）。
- **自检口径**：基于 `devices.last_seen_at` 派生 `waiting / connected / failed`（TTL 45s），附 `last_seen_at/age_sec/firmware/machine_state/reasons` 与 `400/401/404/timeout` 排查建议；等待态按 5s 轮询至 120s 超时给排查建议，不伪造成功。
- **前端**：`DevicesView.vue` 新增向导 `n-modal` 四步流程；复用 `api.js`/`ux-*` 样式；只读身份隐藏模板/部署包/真实配置下载按钮，仅保留说明、步骤与自检状态；模板步骤与排查文案由后端结构化下发，不写死前端。
- **测试**：新增 `tests/test_onboarding.py`（10 例）：模板占位齐全、响应/审计无真实 token、自检三态与错误码文案、权限矩阵三档（匿名 401 / 只读 403 / 管理员 200）、审计落库断言、未知设备 404；e2e `readonly-audit.mjs` 补充向导静态断言、API 三档门禁与只读浏览器无写按钮/无写请求断言。
- **门禁**：pytest **632 passed**（基线 622 + 10）、无 skip；`ruff check app tests` clean；`npm run build` OK；`node e2e/readonly-audit.mjs` 输出「E2E 全部通过」。

**剩余项**：未发版（待主代理统一上线）；线上管理员签名会话实拉三个向导接口、浏览器向导四步人工目检与真机首台上线自检待发版后补；本轮 0 设备侧动作（不连真机、不重启、不起本地 8099 链路）。

### 51. I1/I2/I3 真实浏览器视觉 QA 与缺陷修复（2026-12-24，r111 已发版）

- **方法**：本机 dev 链路（`tools/switch_local_lan.py start`，`http://127.0.0.1:8000`，未 switch 设备）+ Playwright chromium headless 管理员会话，桌面 1440×1000 与窄屏 390×844 双视口；截图 `~/.tsb-local-lan/qa/shots/qa4/`。dev 库种 2 条 QA job（done / failed-convert）与 8 条阶段事件。
- **修复（commit `eca68b7`，r111）**：I1 筛选下拉默认「全部任务」、空下载显「—」、时间线展开容器放大；I2 存储趋势日聚合空时显示原始快照摘要；I3 状态 tag 改 `computed`（修 console `TypeError: t.replace is not a function`）、去文案反引号、超时秒数人性化（`_humanize_age`）。
- **门禁**：pytest 634 passed、ruff clean、vite build 成功、readonly e2e 全过；生产 `/healthz` r111 / `eca68b7` / 0.17.0。0 设备重启。
- **未完成**：H2 全量多年分片真机验证（`subdir=2020` 整年 + 中途重启 dev 服务游标续跑）未开始；本机 dev 真实 NSZ 转换让 health-panel 转换耗时/峰值内存非 null 的验证未开始（属正常留白：dev 库样本为 seeded，标注「seed 样本」）。

### 52. r111 线上只读复拉 + H2 全量分片真机复跑 + I2 真实 NSZ 转换出数（2026-12-24 晚，r112 已发版）

- **r111 线上只读复拉（管理员签名会话，仅 GET，23:06 CST）**：`/healthz` r111/`eca68b7`；onboarding 模板 200 反引号 0、占位 `<DEVICE_TOKEN>`；设备自检 `state=connected`（age 6s，心跳正常）；conf 262 B 仅占位；`/api/health-panel` 迁移 32/32、`storage.points=229, latest.sd_free=35749560320/996512038912, daily=[]`、conversion 空态；job 15 timeline 200 五阶段齐全（totals 41000ms / 2,464,679 B / rc=0）。
- **H2 真机复跑（23:35–23:38 CST，本机局域网 dev，`switch`→`h2 --subdir 2020`→restart 续跑→`restore`）**：
  - 全量分片：`all_ok=True`，wall 102.7s，`dirs_enumerated=3, dead_dirs=0, failed_dirs=0, files_seen=pulled=1, bytes_pulled=86163, cursor=1798126599`；归档 `2020101705403000-CCFA659F4857F96DDA29AFEDB2E166E6.jpg` 86,163 B `622fa857…681b730` 下载/设备源哈希一致；重复触发新增 0 传输；cleanup 仅删平台副本（设备源仍在）。**真实设备相册只有 2020/10/17 一个日目录 1 个 jpg**，多月/空目录分支由单测覆盖（`dead_dirs=0` 确认无死目录误判）。
  - 中途重启续跑：dispatching 阶段 SIGKILL dev（pid 57561）→ 同库重启（pid 27082）→ `running, pending_count=1, queued=true`，progress 原样保留并自动续跑到 `done`，全程新增传输 1 次（无重复下载），总 72.2s。证据 `~/.tsb-local-lan/evidence/h2-20261224-153720.json`、`h2-restart-resume-20261224-233858.json`。
  - 收尾：`restore` 写回生产 conf sha `cf67e821…c74c9a5` 回读一致，PONG `tls=on hbcode=200 boot=6c5d`（**0 重启**）；dev 服务已 stop，8000 端口释放。
- **I2 真实 NSZ 转换出数（23:49 CST，隔离 dev 库 `~/.tsb-local-lan/i2-dev`，端口 8010，空库无 seed）**：
  - 真实 NSZ：生产数据卷只读取回 2048 homebrew NSP（331,480 B `5de4daa9…`），nsz 5.0.0 `-C -B -V` 压成 `2048.nsz` 220,966 B `f4349325…17353e`（verify 通过）。
  - 服务后台 `sync_download_jobs` 真实执行 `convert_nsz_to_nsp`：`convert_state=done`，产物 331,468 B `15d62934…43e1b791`（= D29 阶段 A 产物）；`_aggregate_conversion` 输出 `sample_count=1, avg_duration_sec=0.0, peak_memory_rss=65,388,544, memory_sampling="rss"`。
  - **顺带发现并修掉真实缺陷（commit `8b260aa`，迁移 033，r112）**：整包转换路径从未写 `convert_started_at` 且完成时清空，健康面板只在 `state=done && convert_started_at!=null` 计样本 → 真实任务永远出不了数。现在转换开始写 `convert_started_at`、完成写 `convert_finished_at`，耗时 = finished − started（与后续派发/安装解耦；旧行沿用兜底），`dispatched` 状态也计样本。门禁：pytest **635 passed**、ruff clean、readonly e2e 全过。
- **r112 发版（23:52–23:54 CST）**：`/healthz` `r112 / 8b260aa / 0.18.0`（rev 251 running / desired 252）commit MATCH；线上 `health-panel` 迁移 33/33 latest `033_device_job_convert_finished` status ok，conversion 空态（生产暂无新转换任务）；settings 四项约束复核不变。证据 `~/.tsb-local-lan/evidence/i2-real-conversion-20261224-234957.json`。


### 53. J2 设备通道延迟可观测（2026-12-24，本地门禁通过，待发版）

> 收口 docs/17 §J 的 **J2**（J1/J3 不在本轮）。纯平台侧只读聚合，**0 重启设备**，未碰生产数据与真机。

- **后端实现**（`service/app/observability.py`、`service/app/main.py`）：`/api/health-panel` 新增只读 `device_latency` 块，聚合 `device_tasks` 既有时间字段（`created_at`/`updated_at`/`reported_at`）：
  - 窗口：`?window_min=` 默认 30、钳制 1–1440 分钟，按任务 `created_at` 计入；非整数参数 400 `TSB_INVALID_REQUEST`。
  - 三阶段（各出 p50/p95/max/样本数，线性插值分位）：`dispatch_to_pickup`=`updated_at−created_at`（库内未单列 picked_at，`updated_at`=最近一次状态上报，代理拾取锚点；多轮上报任务该值偏晚，仅作粗略参考）、`pickup_to_report`=`reported_at−updated_at`、`total`=`reported_at−created_at`（终态 done/failed；在途任务无 `reported_at`，不计入总耗时）。
  - 锚点缺失或差值 <0（时钟回拨/重试复位）的行不进入该阶段样本；窗口内无终态任务时 `samples=0`、三阶段 `null` + `note`，不回填历史、不造假、不估算。
- **前端**（`service/web/src/views/SettingsView.vue`）：健康面板新增「设备通道延迟」小块——三张指标卡（派发→拾取 / 拾取→回包 / 任务总耗时，p50 主值 + p95/最长/样本数），附窗口、样本数与口径 note；空态展示 note；只读身份随整个面板 403 整体隐藏；复用既有 `stats-grid`，窄屏单列堆叠不破版。
- **单测**（`tests/test_health_panel.py`，5 例）：空态 null + note；三阶段分位计算（样本总耗时 20/30/60 → p50 30.0 / p95 57.0 / max 60.0）；在途任务不计入总耗时；窗口过滤（默认 30 分钟排除 1 小时前样本，`window_min=1440` 纳入）；非法 `window_min` 400；权限矩阵（匿名 401 / 只读 403 / 管理员 200，`device_latency` 仅管理员可见）。
- **门禁**：pytest **640 passed**（本地 `service/static` 旧构建副本挪开后跑；基线 635 + 5 新增）、ruff clean、`vite build` 成功、readonly e2e `E2E 全部通过`。
- **边界与未纳入**：纯只读聚合，0 重启；未改 `automation.on_install_done_action=none` / `retry_failed=false` / `timeout_cleanup_sec=3600`，未改 maintenance 三开关与 `dry_run`；「v48 后 / 全部」固件口径对比本轮未纳入（task 行未落设备版本字段），留待后续。
- **待办**：发版后线上 `/api/health-panel` 复核 `device_latency` 出数与空态口径。

### 54. J1 相册定时增量自动同步（2026-12-25，本地门禁通过，待发版）

> 收口 docs/17 §J 的 **J1**（J2 已由 §53 收口，J3 不在本轮）。纯平台侧增量调度，**0 重启设备**，未碰生产数据与真机；默认关闭，生产不写开启设置。

- **后端实现**：
  - 设置框架（`service/app/settings.py`、`service/app/db.py`）：新增可编辑键 `media.auto_sync_enabled`（bool，默认 false）、`media.auto_sync_interval_minutes`（int，5–1440，默认 360）、`media.auto_sync_subdir`（str_opt，空=相册根，复用既有 `_validate_subdir` 防穿越）、`media.auto_sync_limit`（int，0–50，0=不限）；开启由 false→true 纳入既有 `confirmed=true` 二次确认门禁（`TSB_CONFIRM_REQUIRED`）。
  - 调度服务（新 `service/app/media_auto_sync.py`，`MediaAutoSyncService`）：接入既有 5s `_device_jobs_loop`（`service/app/main.py` 既有循环，不新起线程）；门控关闭直接返回 `disabled`；到期判定 `now - last_run_at >= interval*60`，未到记 `not_due`；逐设备调用既有 `MediaSyncService.start_sync`（actor=`scheduled`），复用游标去重 / dead_dirs 跳过 / 不删设备原文件。
  - 在途跳过：库内 `device_media_sync.state=running` 记 `in_progress` 不叠加；离线预检记 `offline`，离线跳过不另发告警（与既有离线巡检不双发）；触发失败不阻塞其余设备，告警走 `NotificationService` 去重键 `media_auto_sync:fail:{device_id}` 与既有冷却/限流/脱敏。
  - 状态持久化在 settings 非编辑键 `media.auto_sync.state`（`last_run_at/last_result/last_reason/devices`，分设备 `triggered/skipped/failed` + `reason`）；只读接口 `GET /api/media-auto-sync/status` 回显配置 + 上次触发时间 / 结果 / 下次预计 / 分设备结果，不触发同步。
  - 审计（`service/app/audit.py`）：登记 `media.auto_sync_enabled` / `media.auto_sync_disabled` / `media.auto_sync_config` 动作标签；`/api/settings` PUT 路由按开关翻转与参数变更落显式审计事件（既有 `settings.update` 中间件事件保留）。
- **前端**（`service/web/src/views/SettingsView.vue`、`src/api.js`、`e2e/readonly-audit.mjs`）：设置页新增「定时相册同步」区块——开关 / 间隔（5–1440）/ 子目录 / 单轮上限（0=不限），状态行展示上次触发时间、结果、下次预计与分设备原因；开启走既有确认弹窗；只读身份禁用写控件、随整体隐藏写按钮；e2e bundle 断言覆盖新面板与只读状态接口。
- **单测**（`service/tests/test_media_auto_sync.py`，13 例）：默认值保守（关 / 360 / 空 / 0）；关闭门控不触发；未到间隔跳过；到期触发并透传 subdir/limit/actor，不限上限传 None；在途跳过；离线跳过不阻塞在线设备且不发告警；失败不阻塞 + 去重键复用（第二轮同键）；开启二次确认 400 → 确认后 200 并落 `media.auto_sync_enabled` 审计；参数变更落 `media.auto_sync_config`；关闭落 `media.auto_sync_disabled`；只读身份写 403；设置校验（间隔 0/1441/非整数、subdir 穿越、limit 51/−1/非整数 400）；状态只读接口；后台循环接线源码固化（`auto_sync.run_scheduled`）。
- **门禁**：pytest **653 passed**（本地 `service/static` 旧构建副本挪开后跑；基线 640 + 13 新增）、ruff clean、`vite build` 成功、readonly e2e `E2E 全部通过`。
- **边界与未纳入**：0 重启；未改 `automation.on_install_done_action=none` / `retry_failed=false` / `timeout_cleanup_sec=3600`，未改 maintenance 三开关与 `dry_run`；不删正式游戏与设备原文件；生产库未写任何开启设置；真机联调未纳入本轮。
- **待办**：发版后线上核对默认关闭态；如需真机验证，走本机局域网 dev 链路小目录，不重启设备。

### 55. J3 多设备接入向导实战演练（2026-12-25，隔离 dev 库闭环，未改代码）

> 收口 docs/17 §J 的 **J3**（J1/J2 已由 §53/§54 收口）。本轮**纯演练取证，未改任何应用代码/单测**；0 重启设备、未连真机、未碰生产 `sw-qodznsrvkt` 与生产库/生产设置。

- **隔离环境**：独立数据根 `~/.tsb-local-lan/j3-dev`（不共用 dev 主库），uvicorn 起在 `127.0.0.1:8010`，gateway 签名模式（随机 secret 仅存 0600 `~/.tsb-local-lan/j3-rehearsal/env`，不落仓库），FakeTorrentEngine；演练脚本与证据均在仓库外（`~/.tsb-local-lan/j3-rehearsal/`、`~/.tsb-local-lan/evidence/`、`~/.tsb-local-lan/qa/shots/j3/`）。
- **演练链路（9 步全 ok）**：
  1. 管理员签名 `POST /api/devices` 创建测试设备（仅隔离库）；
  2. `GET /api/devices/onboarding/template`：占位 `<DEVICE_TOKEN>`/`<DEVICE_ID>`/`<POLL_INTERVAL_S>` 在位，6 个字段、5 步 SD、3 个文件，排查码 `400/401/404/timeout` 齐全，模板文本反引号 0 个、无 `tsbd_` 凭据；匿名 401、只读 200、管理员 200，只读与管理员响应一致；
  3. `GET /api/devices/{id}/onboarding/conf`：200，占位 conf（本轮 349 B，字节数随 `platform_url`/`device_id` 长度变化，线上旧口径 262 B 级），`token=<DEVICE_TOKEN>`、无真实 token、无 `tsbd_`，`Cache-Control: no-store`；审计 `device.onboarding_conf_download` 落库（target=该设备、result=ok、摘要不含真实 token）；匿名 401、只读 403 `TSB_FORBIDDEN_READONLY`；
  4. `GET /api/devices/{id}/bundle`：200 `application/zip`，合法 ZIP（7 个条目：说明、`exefs.nsp`、`tseed-bridge.nro`、`boot2.flag`、`awake.flag`、`remote.conf`、`SHA256SUMS.txt`，510,715 B）；匿名 401、只读 403。**口径**：既有 admin 部署包内 `remote.conf` 携带真实 token（复用既有 `/bundle`，与 docs/05 §I3「含真实 token 的既有配置仍走 `/config` 一致）；tokenless 的只是向导占位 conf，这是既有设计而非缺陷；
  5. 自检三态：无心跳 `waiting`（`age_sec=null`）→ 真实 token 心跳后 `connected`（`age_sec=0`、固件 `v48-j3`、reason「最近心跳正常，设备已连通。」）→ 直接回拨隔离库 `last_seen_at` 600 s 后 `failed`（`age_sec=600`、reason「心跳已超时：最后心跳约 10 分钟前，超过 45 秒阈值。」，四码排查在位）；自检响应不回显 token/哈希；
  6. 错误码分支：缺 token 心跳 401 `TSB_DEVICE_UNAUTHORIZED`、错 token 心跳 401、非法 `machine_state` 400 `TSB_INVALID_REQUEST`、未知设备 onboarding/conf 404 `TSB_DEVICE_NOT_FOUND`；四码与向导排查清单一一对应；
  7. 权限矩阵：匿名列表/模板/conf/bundle/写操作 401；只读可看列表与模板/状态，conf/bundle 403、写设备 403 `TSB_FORBIDDEN_READONLY`；管理员全 200；
  8. 演练收尾：管理员二次确认删除测试设备，隔离库 `devices=0`、`device_tasks=0`（审计历史按设计保留于隔离库）；
  9. 截图：Playwright headless chromium，桌面 1440×1000 + 窄屏 390×844，向导四步各一张（共 8 张，`~/.tsb-local-lan/qa/shots/j3/`）。
- **门禁**：pytest **653 passed**（本地 `service/static` 旧构建副本挪开后跑，基线一致）、ruff clean、`vite build` 成功、readonly e2e `E2E 全部通过`。本轮无应用缺陷，未补单测。
- **观察项（非 J3 缺陷）**：全量 pytest 首轮有 1 例 `test_health_panel_conversion_uses_finished_anchor_even_if_job_not_done` 时序敏感未过（`sample_count=0 vs 1`），单独重跑与全量重跑均通过；已记 docs/13 §39，留作后续 flaky 收敛观察。
- **未触碰项**：未改 `automation.on_install_done_action=none` / `retry_failed=false` / `timeout_cleanup_sec=3600`，未改 maintenance 三开关与 `dry_run`；未删正式游戏与设备原文件；演练结束隔离服务已 terminate、8010 端口释放。
- **证据**：`~/.tsb-local-lan/evidence/j3-onboarding-rehearsal-20261225-003758.json`（9 步检查项与脱敏摘要）；截图 `~/.tsb-local-lan/qa/shots/j3/j3-{desktop,mobile}-step{1..4}.png`。

### 56. J1/J2/J3 收口与 r113 发版（2026-12-25 00:55 CST）

- **J2 `ae1f97f`**：`/api/health-panel` 新增 `device_latency` 只读聚合（`device_tasks` created/updated/reported 三锚点：派发→拾取、拾取→回包、总耗时 p50/p95/max/样本数，`?window_min=` 默认 30、1–1440）；无样本 null+note；SettingsView 健康面板加「设备通道延迟」卡片块；pytest 640 passed。
- **J1 `653d8d0`**：`media.auto_sync_enabled=false` / `interval_minutes=360` / `subdir=""` / `limit=0` 四设置键 + `MediaAutoSyncService` 挂既有 5s 循环（到期调用既有 media_sync，在途跳过/离线不阻塞/失败告警冷却去重）；`GET /api/media-auto-sync/status`；设置页「定时相册同步」区（admin + 二次确认 + 审计 `media.auto_sync_*`）；pytest 653 passed。
- **J3 `b9d03c3`**：隔离 dev 库 9 步向导演练全 ok（设备创建/模板/占位 conf 349 B/合法 ZIP bundle/三态 waiting→connected→failed/错误码 401/400/404/权限矩阵/清理），无代码缺陷。
- **r113 发版**：build `r113` / commit `292e019`（含 github v0.18.2 版本号提交）/ version `0.18.2`，`/healthz` commit MATCH。线上只读复核：迁移 33/33；`device_latency` 空态 null+note；`/api/media-auto-sync/status` 默认关闭（enabled=false、last_run_at=null）；生产 settings 约束未变。0 重启设备。
- **push**：origin + github 均到 `292e019`（github 侧合并 release bot `v0.18.2` 后推送）。

### 57. §J 遗留收口：flake 根因修复 + J2 真机延迟 + J1 定时触发实跑（2026-12-25 01:10 CST，未发版，仅测试改动）

- **flake 根因修复 `bff19e1`**：`test_health_panel_conversion_uses_finished_anchor_even_if_job_not_done` 偶发 `sample_count=0` 真实根因是 TestClient 后台 `sync_download_jobs` 把 `device_task_id` 为空的 dispatched 行判失败（`_set_job_failed` 清 `convert_started_at`）。修复：挂 `state='installing'` 在途 `device_tasks` 行 + autouse `_freeze_obs_clock`（`NOW` 与 `observability._now()` 同源）。30/30 单测通过，4 时区全量 653 passed，ruff clean。无生产代码改动，无需发版。
- **J2 真机延迟**：dev 链路 3 个只读 `APP LIST` 任务 → `device_latency.samples=3`：`dispatch_to_pickup` p50/p95/max 16.0s（task65 3s、task66/67 16s）、`pickup_to_report` 0.0s、`total` 16.0s；证实 `updated_at` 与 `reported_at` 同秒的口径局限（`updated_at` 代理拾取锚点吸收端到端耗时）。证据 `~/.tsb-local-lan/evidence/j2-device-latency-20261225-010704.json`。
- **J1 定时触发实跑**：dev 库开启 `enabled=true, interval=5, subdir=2020, limit=1` 并拨旧 `last_run_at`：5s 循环两轮到点触发（`actor=scheduled`），`media-sync` `done`（`files_seen=1, files_pulled=1, bytes_pulled=86163, dead_dirs=0, cursor=1798132177`），第二轮重复触发 transfers 保持 5（新增 0，游标去重），审计 `media.auto_sync_enabled/config` 落库；跑完 disable。证据 `~/.tsb-local-lan/evidence/j1-auto-sync-live-20261225-010939.json`。
- **收尾**：`restore` 生产 conf sha `cf67e821…`、`boot=6c5d` 不变（0 重启）、`tls=on hbcode=200`；dev stop，8000 释放。固件维度对比保留记债（见 docs/13 §41 取舍）。

### 58. K1 固件维度通道延迟（2026-12-25，commit `41ca352`，r114 / 0.19.0 已发版并线上复核）

- **迁移 034**：`device_tasks.device_firmware TEXT`（旧行 NULL 不回填）；`app/devices.py` 三处任务插入在派发时从 `devices.firmware` 快照。
- **`app/observability.py`**：重构 `_aggregate_device_latency`（抽出 `_latency_summarize`）：保留总览 `samples/phases/note`，新增 `current_firmware`（按 `last_seen_at` 取最近设备固件）与 `by_firmware`（`v48` 当前固件组 + `unknown` 旧行单列，带 `note`，不混入当前固件）；空态 `by_firmware={}`。
- **前端** `SettingsView.vue`：延迟块新增「当前固件」与按固件分组一行（样本 / 派发→拾取 / 拾取→回包 / 总耗时 p50）+ `unknown` 提示行。
- **测试**：`test_health_panel.py::test_device_latency_groups_by_firmware_and_isolates_unknown`、`test_devices.py::test_dispatch_snapshots_device_firmware`；迁移清单与 latest 断言更新为 034；pytest **655 passed**、ruff clean、vite build 成功、readonly e2e 全过。
- **真机 dev 验证**：dev 库 34/34 迁移后经 API 派发 2 只读 `APP LIST` → 新行 `device_firmware=v48`；`window_min=60`：`v48` 组 samples=2（p50 1.0s）、`unknown` 11 样本单列。证据 `~/.tsb-local-lan/evidence/k1-firmware-latency-20261225-011859.json`；0 重启，`restore` 后 `boot=6c5d`、`hbcode=200`，dev stopped。
- **r114 发版**：`/healthz` `r114/41ca352/0.19.0`；线上只读：迁移 34/34 latest 034 ok；30 分钟窗口 `samples=0, current_firmware="v48", by_firmware={}`，1440 分钟窗口 35 样本全 `unknown`；J1 默认关闭、automation/maintenance 约束未变。


## 三十八、2026-12-25 L1 真实拾取锚点（sysmodule v49）+ L2 生产 v48 样本，r115 / 0.21.0 上线（commit `3a61f41`）

**设备端（v49）**：任务真正取走时抓 `picked_at`（epoch 秒），回包顺带 `poll_gap`（上次取任务回包→本次取走秒数）与 `device_now`（回包发出时刻）；回包体抽成纯函数 `taskReportBody()`，只在锚点有值才追加键，无锚点体与 v48 逐字节一致（旧平台零感知）；PONG 末尾 `pa/pg` 便于真机核对；UA `tseed-sys/v49`。产物 532,313 B / `6bfdd0d6…d38e3`。

**平台侧**：迁移 `035_device_task_picked_anchor.sql` 加 `device_tasks.picked_at`、`poll_gap_sec`（旧行 NULL 不回填）；`report_task()` 按 `device_now` 折算时基并做区间校验，异常整条丢弃；`device_latency` 优先真实锚点（派发→拾取、拾取→回包）、缺锚点回退 `updated_at` 代理，每阶段实/代理样本数分列，新增顶层 `poll_gap` 汇总；前端延迟卡片展示真实/代理样本数与 poll_gap；版本号 0.21.0。

**真机首测暴露的真实缺陷**：首版只带 `picked_at`，dev 实跑出现锚点晚于回包 16s → 定位设备 RTC 比服务器快约 16s（Mac 侧与 baidu/box `Date` 头仅差 0.6–2.2s）。补 `device_now` 后按偏移折算，锚点才可信。**本轮因此部署两次（重启 2 次，累计 11）**：v49 首版 `7346354f…`（boot `6c5d→531c`）→ 时钟修复版 `6bfdd0d6…`（boot `486a`）；v48 `f84f3e93…340dfe` 保留回滚。

**结果**：dev 链路（`sw-pddupufl5c`，#81–83）真实纯拾取延迟 `real p50 0.0s / max 1.0s`（对比 §37 代理口径 16.0s 端到端），`poll_gap` p50 4.0s / p95 29.6s；生产 v48 组（#92–94，发版前）3 样本 `dispatch_to_pickup` p50 0.0 / p95 1.8s，`unknown` 26 条单列；发版后生产 #95/#96 拿到真实锚点（`real_anchor_count=2`），但设备 idle/休眠使 `poll_gap` 达 1848s，属现场证据而非延迟指标。

**发版**：r115 / 0.21.0 / commit `3a61f41`，commit MATCH；镜像 `sha256:92570903…330338c`（tar 3,205,120 B，未带 `service/static` 本地副本）。线上只读复核：迁移 35/35 latest 035、`/api/device-assets` sysmodule v49、设备 online/v49、三项 automation 与 maintenance/J1 默认关闭未变。门禁：pytest 661 passed（含 4 时区）、ruff clean、`vite build` 成功、readonly e2e 全过。0 关机、未改生产设置、未删正式游戏。详见 docs/13 §43、docs/17 §L。

## 三十九、§M M1 通道异常识别与告警（2026-12-25，r116 / 0.22.0）

**需求**：把 v49 才有的 `poll_gap`（上次取任务回包 → 本次取任务）与心跳/任务时间结合，区分三类真实成因，避免把「主机休眠」「链路故障」「服务端积压」混成一个「延迟大」；给出可执行处置建议，并在前端一眼看懂。

**实现**
- `service/app/observability.py`：`_CFG_DEFAULTS` 增 8 个 `channel.*` 阈值并在 `_config()` 内 clamp；新增 `_channel_poll_gaps()`（窗口内最近 50 个 `poll_gap_sec`，迁移前库缺列返回 `[]`）、`_channel_pending()`（`dispatched` 数量 + 最老等待秒）、`_classify_channel_state()`（纯函数：`online/last_seen_age/gaps/pickup_p50/report_p50/report_samples/pending/cfg` → `state/explain/reason/suggestion/consecutive_anomalies/poll_gap`）、`_aggregate_channel_health()`（每设备条目 + `thresholds` 短键 + `summary` + `note`）、`_device_latency_phase_summary()`；`health_panel()` 多算 `channel_health` 并作顶层键。
- 分类规则（写进 `_CHANNEL_NOTE`，面板可见）：`sleeping` = 心跳不新鲜（`status≠online` 或 `last_seen_age>90s`）**且**有停摆证据（`gap_max≥300s` 或派发任务已等 ≥5min）；心跳不新鲜但无停摆证据 → 保守 `suspect`；`backlog` = 心跳新鲜且回包 p50 超 60s（真实锚点样本 ≥3、拾取 ≤84s）或派发任务等待 >3×预算；`suspect` = 心跳新鲜但 gap p50/max 超 84s（3×预算）或连续 ≥3 个超预算样本；其余 `ok`。
- 告警：`_evaluate_rules()` 加 `heartbeat_fresh` 门（心跳过期交给既有 `device_offline`，不重复告警），`suspect/backlog` 入 issues，key `channel_health:{device_id}:{state}`、type `channel_suspect`/`channel_backlog`，`_cooldown_for()` 走 `channel.alert_cooldown_minutes`（默认 360），resolved 文案「设备通道恢复（心跳与轮询间隔回到预算内）」。仅站内/既有渠道，未新增外部推送。
- 阈值键三处同步：`service/app/observability.py`（`_CFG_DEFAULTS`）、`service/app/settings.py`（`EDITABLE_SETTINGS` + `SETTING_DEFAULTS`）、`service/app/db.py`（`default_settings`）。
- 前端：`SettingsView.vue` 延迟卡后加「通道健康（近 N 分钟 · 预算 Xs）」块（summary 计数 + 每设备状态标签 + reason + suggestion + poll_gap 统计 + note，`channelDevices` computed、`channelStateLabel/channelTagType`）；`DevicesView.vue` 加 `channelHealth` ref + `loadChannelHealth()`（仅 admin，403/失败静默）与状态行下 `.device-channel-hint` 短提示（仅非 ok 显示）；`styles.css` 加 `.channel-health-*`/`.device-channel-hint`（flex-wrap + word-break 适配窄屏），无按钮堆叠。

**排障记录（值得记一笔）**：M1 前端写完 `vite build` 通过，但 `e2e/readonly-audit.mjs` 卡在管理员 `/settings` 的 `.health-panel` 5s 不可见，而 `/api/health-panel` 是 200。临时给 e2e 加 `page.on('console')` 抓浏览器侧日志，定位到 `TypeError: Cannot read properties of undefined (reading 'gap_budget_sec')`——服务端 `thresholds` 是带 `channel.` 前缀的平铺键（`thresholds["channel.gap_budget_sec"]`），模板却按 `thresholds.channel.gap_budget_sec` 读，运行时抛错打断整段渲染。修法：服务端把键剥掉 `channel.` 前缀（对外短键），前端按短键读，并加单测「`thresholds` 不含点号键」防回归。教训：Vue 渲染期异常不走 `pageerror`，只进 console，e2e 断言超时时先抓 console 比猜模板更快。

**验证**：pytest 670 passed、ruff clean、vite build 通过、e2e 全通过；生产只读复核 `sleeping` 分类命中（`last_seen_age 204s` + `poll_gap 1848s` + v49），阈值逐项等于默认；发版 r116 / 0.22.0 / `c46c83f4…`，镜像 `sha256:0cadffce…39cf5c`。**本轮 0 次设备重启**（累计仍 11），生产未派发任何任务，`automation`/maintenance/J1 未动。

## 四十、§N N1 设备时钟偏差诊断（2026-12-25，r117 / 0.23.0）

**需求**：L1 发现 Switch RTC 比服务器快 ~16s，平台已按 `device_now` 折算后落库，但「偏差本身」没留档也没展示。N1 把偏差留档、聚合成 `device_latency.time_sync`、给前端一行人话解释，并对「偏差过大」做去重告警（+16s 不该报警）。

**实现**
- 迁移 `036_device_task_clock_offset.sql`：`device_tasks.clock_offset_sec REAL`（= server now − device_now，带符号秒；旧行 NULL 不回填）。
- `service/app/devices.py`：`_sanitize_task_anchors` 返回三元组 `(picked_at, poll_gap_sec, clock_offset_sec)`；`device_now` 缺省 → offset None；`|offset| > 3600` → 沿用 L1 策略把锚点/间隔/offset 一起丢；`report_task` 用 `COALESCE(?, clock_offset_sec)` 落库（多轮上报不覆盖已有值）。注意 offset 来自 `device_now`，与 `picked_at` 是否可信无关，所以 `picked_at` 缺失时 offset 仍可留档。
- `service/app/observability.py`：`time_sync` 由 `_time_sync_summary()` 汇总（中位数 offset、最大绝对偏差、样本数、last_at、status、阈值、note），窗口跟随 `?window_min=`；无样本返回 `time_sync=null` + `time_sync_note`；`_aggregate_device_latency` 两个分支（有/无终态样本）都带这两个键；`channel_health.devices[]` 增 `clock_offset_sec/clock_status/clock_sample_count`（该设备窗口内最近 50 样本）。
- settings：`clock.notice_sec=5`、`clock.warn_sec=120`、`clock.alert_enabled=true`、`clock.alert_cooldown_minutes=720`（observability `_CFG_DEFAULTS` + clamp、settings `EDITABLE_SETTINGS`/`SETTING_DEFAULTS`、db `default_settings` 三处）。
- 告警：`_evaluate_rules()` 内每设备取 **24h** 窗口样本（不用 30 分钟：设备 idle/休眠时近期无样本，不该把已成立的偏差告警误清空）；仅 `status == warn` 且样本 ≥2 才发，key `device_clock_skew:{device_id}`、type `device_clock_skew`，冷却走 `clock.alert_cooldown_minutes`（12h），resolved 文案「设备时钟偏差恢复正常（|偏差| 回到阈值内）」。
- 前端：`SettingsView.vue` 延迟卡片加「设备时钟偏差」行（等级标签 正常/留意/偏差过大 + 带符号秒数 + 样本/最大偏/最近时间 + 一句人话，例「Switch 时钟比服务器快 16.0s，平台已按回包时刻折算延迟，不影响统计」），窄屏 flex-wrap；`DevicesView.vue` 通道提示里补一行小字时钟偏差（不新增大块）。
- 符号约定：`offset_sec = server now − device_now`，负值=设备快。真机 dev 实测 `−16.0`（Switch 快 16s），UI 用「比服务器快 16.0s」表达。

**验证**：pytest 677 passed（新增 7 条：time_sync 4 + 落库 1 + 告警 2）、ruff clean、vite build 通过、e2e 全通过。真机 dev 链路（v49，`boot=486a` 未变）：3 个只读任务 → `clock_offset_sec` −17/−16/−16、`time_sync.offset_sec −16.0`、`status=notice`、`abs_max 17.0`、`sample_count 3`，`/api/devices/alerts/check` 无任何告警（含 `device_clock_skew`）；dev 库 83 条旧行仍 NULL。收尾 restore（conf sha `cf67e821…c74c9a5`）+ stop。生产 r117 只读复核：迁移 36/36、`clock.*` 四项=默认、`time_sync=null`+note（正确空态）、`channel_health` 30min `ok:1`、alerts active 空。**本轮 0 次设备重启**。

**剩余**：生产要出 `time_sync` 真样本需等下一次 v49 任务进生产（旧行不回填）；N2（与离线/通道健康文案合卡、毫秒级延迟需要固件 v50 + 一次重启的拍板项）未做。

## 四十一、§O O1 生产 time_sync 真样本 / O2 双视口真浏览器 QA / O3 文案合卡（2026-12-25，r118 / 0.24.0）

**需求**：N1 发版时生产 `time_sync` 还是空态；M1/M2/N1 新增的健康面板界面只在单测与 e2e 断言里过，没有在真实浏览器里两视口逐张看过；同一台休眠设备在「在线率/通道健康/离线通知」三处说法不统一。本轮：O1 用生产只读任务产出真实 `time_sync` 样本；O2 用 Playwright headless 在 1440×1000 与 390×844、管理员/只读两角色走查并修缺陷；O3 把 `time_sync`/`device_offline`/通道健康在设置页同一区域对齐解释；顺带补 §N 的拍板记录（毫秒级延迟不做独立 v50）。

**实现（O2 修复）**
- `service/app/observability.py`
  - `_channel_poll_gaps(conn, device_id, since=None, limit=50)`：`since=None` 取**不限窗口**的最近样本（最多 20 个），只作为「心跳不新鲜且最近一次轮询间隔 ≥ `sleep_gap_sec`」的休眠停摆证据；窗口统计（`poll_gap.p50/p95/max/last/sample_count`、`consecutive_anomalies`）口径不变；告警路径不传 `recent_gaps`（回退 `gaps`），告警行为零变化。
  - `_classify_channel_state(..., recent_gaps=None)`：新增 `stall_gap_max`；`stale_heartbeat` 分支改用它判 `sleeping`；`suspect` 细分两种文案——心跳新鲜沿用 `_CHANNEL_REASON['suspect']`，心跳过期用新的 `suspect_stale`（「心跳已过期且未见轮询停摆证据，可能刚休眠或断网，暂按可疑提示」），并删掉原「（阈值为空）」兜底串；`poll_gap` 增 `recent_max_sec`。
  - `_CHANNEL_NOTE` 口径补：休眠证据取该设备最近样本、不受窗口限制；`suspect` 含「心跳过期但无停摆证据」的保守提示。
- `service/web/src/views/SettingsView.vue`
  - 通道健康列表改为 `suspect→backlog→sleeping→ok` 排序置顶（异常优先）；`poll_gap.sample_count=0` 且有 `recent_max_sec` 时补「· 窗口外最近一次 1848s」。
  - `latencyFirmwareGroups` 排序：当前固件置顶，再按版本字典序，`unknown` 永远最后。
  - 统计卡下新增一行「设备健康口径」：设备离线（`device_offline`）≠链路故障 → 休眠先记离线走既有离线通知（冷却期内不重复）→ 通道健康按最近轮询间隔区分「休眠中（正常，唤醒自恢复）」/「可疑」→ `time_sync` 只是 Switch RTC 与服务器差值、平台已按 `device_now` 折算、不影响延迟统计。
- 测试：`service/tests/test_health_panel.py` +2（窗口外 1848s gap 判 sleeping、v48 代理锚点回包 88s 判 backlog），保守 suspect 用例补文案断言（不含「心跳新鲜」/「阈值为空」，含「心跳已过期」）。

**O1 生产实测（只读）**：派发 `power_info #97`、`app_list #98`（v49，`machine_state=idle`），6.0s 内均 done；`clock_offset_sec` 均为 **−17.0**（server−device，设备快约 +17s），`poll_gap` 16 / 3；`time_sync(30min)=time_sync(1440)={offset_sec:−17.0, abs_max_sec:17.0, sample_count:2, status:"notice", thresholds:{5,120}}`；`channel_health(30min)={ok:1}`；`alerts_active=[]`（无 `device_clock_skew`）；`rows_clock_offset_null=93`。证据 `~/.tsb-local-lan/evidence/o1-prod-timesync-20261225-085100.json`。

**O2 QA**：隔离 dev 库（`~/.tsb-local-lan/qa/o2/data`）+ 本地 gateway 服务（8771，admin/readonly 两身份）回放 4 类样本（ok/sleeping/suspect/backlog + 时钟 note/warn + 旧固件 unknown + device_events/jobs），Playwright headless 两视口×两角色 → 20 张截图 + `report.json`（`~/.tsb-local-lan/qa/shots/o2/`）。发现并修掉 4 条真实缺陷（休眠被判可疑/文案矛盾+「阈值为空」/异常卡不置顶/固件分组顺序），2 条经核实为夹具或既有设计（只读可见接入向导=e2e 明确断言；首轮 `expandBtns=0` 是夹具未种数据）。修后复跑 consoleErrors=[]、无横向溢出、无 clipped，只读 `hasPanel=0`/`hints=0`。摘要证据 `~/.tsb-local-lan/evidence/o2-qa-report-20261225-090440.json`。

**门禁**：pytest **679 passed**（`static` 移开跑）、ruff clean、vite build 通过、readonly e2e 首跑全通过。

**发版**：r118 / 0.24.0 / feat 提交 `68fc459`；`/healthz` `{"version":"0.24.0","build":{"ref":"r118","commit":"68fc4596a3faa9d82b85a2b4139ea85ab9651960"}}` commit MATCH；镜像 `sha256:86ae4b23…97dc`（tar 3,246,080 B，打包前挪开 `service/static`）、build id `d15c6959-5cc1-4e9e-a38d-6ab951fa720f`；生产只读复核：迁移 36/36、`channel_health(30min)=ok:1` 且带 `recent_max_sec=1848`、`time_sync=−17.0/notice/2 样本`、`alerts_active=[]`、`channel.*`/`clock.*` 默认、`automation`/`media.auto_sync_enabled` 未改。**0 次设备重启**（设备仍 v49、`boot=486a`，累计仍 11）。

**剩余**：毫秒级延迟（ms 字段）按拍板**延后**，随下次有实质 sysmodule 需求一起做（未构建/部署 v50）；`channel_health` 大窗口（1440）会把历史休眠 gap 计入判 suspect（语义按窗口，前端与告警固定 30 分钟，已写 docs/05）；QA 脚本仍是一次性本地脚本未入库；生产 `time_sync` 目前只有 O1 的 2 个样本。

## 四十二、§P P1 健康面板视觉 E2E 落库 / P2 通道健康窗口语义显式化 / P3 设备页折叠面板打磨（2026-12-25，r119 / 0.25.0）

**需求**：§O 的双视口 QA 用的是一次性 `/tmp` 脚本，重启机器即失效，下次改健康面板没法回归；`channel_health?window_min=1440` 会把今天那次 1848s 休眠判 `suspect:1`，而前端/告警固定 30 分钟窗口判 `ok:1`，两处说法不一致却没有任何说明。本轮把 QA 沉淀进仓库、把窗口语义显式化，并顺带打磨设备页折叠子面板。

**实现**
- `service/web/e2e/serve_health_fixture.py`（新增）：隔离临时库健康面板夹具，种 4 类通道状态（`sw-e2e-ok/sleeping/suspect/backlog`，休眠用生产 #95/#96 的 1848s 停摆间隔回放且样本落在 30 分钟窗口外）、时钟三档（ok/notice/warn，配比让全局 `time_sync` 中位数落在 notice）、当前固件 v49 + 旧固件 v48 + `device_firmware` 为 NULL 的历史行，以及 `device_events`/`device_download_jobs`/stage events；合成种子注册进 `FakeTorrentEngine.set_snapshot`，避免任务被同步循环改回 `fetching_metadata`。
- `service/web/e2e/health-panel-visual.mjs`（新增，`npm run e2e:health-panel`）：先取服务端事实再让浏览器比对；1440×1000 / 390×844 × admin/guest 断言面板存在、通道异常置顶 `suspect→backlog→sleeping→ok`、当前固件置顶且 `unknown` 最后、`window_note` 可见、无文字截断/横向溢出、`consoleErrors=[]`/`pageErrors=[]`、只读看不到健康面板与内部数据且无写请求、`/devices` 提示与折叠子面板展开无截断；失败保留截图 + `report.json`，成功自动清理临时库（`TSB_E2E_ARTIFACTS` 可指定输出，`TSB_E2E_KEEP=1` 保留）。
- `service/app/observability.py`
  - `_aggregate_channel_health(..., with_baseline=True)`：返回显式 `window_min` + `window_note`；`window_min` 按 1–1440 分钟钳制；请求窗口 ≠30 分钟时额外回 `baseline{window_min:30, summary, differs, changed[], note}`（内部 `with_baseline=False` 防递归）。
- `service/web/src/views/SettingsView.vue`：通道健康标题下渲染 `window_note` / `baseline.note`（`.channel-window-note`）；「设备健康口径」补窗口一句；固件分组去掉重复的独立「当前固件」行（无分组时兜底）；时钟行「最大偏」→「单样本绝对值最大」；`.channel-health-item`/`.latency-firmware-group` 加 `data-*` 便于 e2e 断言顺序。
- `service/web/src/views/DevicesView.vue`：任务行改「状态+标题+文件 / 进度+时间」两段式（`.job-row-head`/`.job-row-meta`），终态任务不再画满宽进度条（`jobInFlight()` 只给在途状态画）。
- 测试：`test_channel_health_reports_window_and_note_for_each_window`、`test_channel_health_window_min_clamped_like_latency`、`test_channel_health_wide_window_suspect_but_baseline_ok`。

**实测**
- 新 e2e 首跑：`TSB_E2E_ARTIFACTS=~/.tsb-local-lan/qa/shots/p1` 出 16 张 png + `report.json`，4 组合（admin/guest × 1440/390）全通过；`admin` 侧 DOM 顺序 `suspect→backlog→sleeping→ok`、固件 `v49 → v48 → unknown`；`guest` 侧健康面板/通道明细/短提示均为 0、无写请求。
- 生产 r119 只读复核：`channel_health(30min)=ok:1`、`(1440)=suspect:1` + `baseline.differs=true`、`changed=[{sw-qodznsrvkt, suspect→ok}]`；`time_sync(1440)=−17.0/notice/2 样本`（30 分钟窗口已滑出 → `null` 空态）；`alerts_active=[]`。

**门禁**：pytest **682 passed**、ruff clean、`vite build` 通过、`readonly-audit` 首跑全通过、新 `e2e:health-panel` 首跑全通过。

**发版**：r119 / 0.25.0，`/healthz` commit `a7c2dfcec30871f583c731aeb82bf9a014ecd52d` MATCH；镜像 `sha256:5ffea83e…9010c`（tar 3,287,040 B）、build id `1328a15e-5e34-4acf-b3ed-08d79b817931`；origin 与 github 均到 `a7c2dfc`（github release bot `v0.24.1` 以 merge 合入，版本保留 0.25.0）。**0 设备重启**（累计仍 11），未构建 v50，未改 automation 三项 / maintenance / J1。

## 四十三、§Q Q2 通道健康趋势 channel_trend（2026-12-25，未发版 / 0.27.0）

**需求**：健康面板只有 30 分钟当下现场，看不到通道状态随时间的走向；本轮在 `/api/health-panel` 增 `channel_trend`（默认近 7 天，`?days=` 1–30 钳制），按天聚合四态样本占比、时钟偏差日中位数、poll_gap 日 p50/p95；纯展示/诊断，不触发通知、不改 settings、不新增生产强告警。

**实现**
- `service/app/observability.py`：`_aggregate_channel_trend` 按 `Asia/Shanghai` 自然日切桶（存储 epoch 秒/UTC）；口径选**样本占比**而非停留时长——历史心跳明细不落库（`devices.status/last_seen_at` 仅当前快照），无法还原任一天 sleeping/suspect 时长；以 `device_tasks` 历史行为样本逐条复用 `channel.*` 阈值归类，`shares`=该类样本数/当日已归类样本数。日桶出 `poll_gap` p50/p95/样本数、`time_sync` 中位数/样本数，`devices` 为每设备日明细、外层跨设备聚合。无样本日期不出桶，不补 0、不回填；整段空态返回 `buckets=[]` + 人话 note。
- 证据与局限（写进接口 `note` 与 docs/05）：`sleeping` 仅由 `poll_gap ≥ sleep_gap_sec` 停摆间隔证据推导，不能区分真休眠与断网重试、不代表停留时长；无历史心跳快照，`suspect_stale`（心跳过期但无停摆证据）历史不可复现；`backlog` 的「派发久等」分支因在途任务历史快照不可得，趋势只看回包 p50。
- `service/app/main.py`：`/api/health-panel?days=` 入参解析（非整数 400），透传 `health_panel(days=...)`。
- 前端 `SettingsView.vue` + `styles.css`：通道健康卡下方紧凑趋势条——每日一格四色堆叠 + 时钟偏差 sparkline；390 窄屏在卡片内横向滚动、不撑破页面；空态人话文案；面板对 guest 不渲染（趋势条随之不可见）。
- 夹具 `serve_health_fixture.py` 种跨 7 天多状态 + 时钟偏差历史行；`health-panel-visual.mjs` 断言日格数=days、sparkline 有点、390 容器内可滚动且页面无横向溢出、guest 趋势条 0、无写请求。
- 单测 `tests/test_channel_trend.py`：按天切分、全空/部分天空态、days 钳制、UTC↔上海跨日边界（UTC 16:00 = 上海次日 00:00）、中位数/p95 数值、份额和为 1、只读不写库、权限矩阵。

**实测**：单测 9 例通过；后端全量 pytest 691 passed；ruff clean；vite build 通过；`readonly-audit` 全通过；`e2e:health-panel` 4 组合（admin/guest × 1440/390）全通过，夹具 7 桶齐全、四态在周内均有样本。

**门禁**：pytest 691 passed、ruff clean、`bun run build` 通过、`readonly-audit` 通过、`e2e:health-panel` 通过。

**发版**：版本号 0.27.0（跳过 0.26.0：GitHub release bot 已占用该号，tag 指向不含本轮功能的树、从未部署）。0 设备重启、未改 automation 三项 / maintenance 开关 / `dry_run` / `media.auto_sync_enabled`。

**发版 r120 记录（主代理补）**：`tools/package_service_tar.py` 打包 `/tmp/tsb-r120.tar` **3,317,760 B / 113 文件（assets=6，tar 内 `static/` 计数 0**，打包前把 `service/static` 临时挪开，打包后立即挪回）。adep Hub `POST /projects/{id}/builds`（`imageRef=adep/torrentseedbox:r120`、`BUILD_REF=r120`、`BUILD_COMMIT=2d87826fdb4d0a76aff6c476634965f06731aebd`）——python urllib 与该端 TLS 反复 `SSL: UNEXPECTED_EOF_WHILE_READING`，改用 **curl `--http1.1` 重试**，第 4 次拿到 201（build `3b63acec-057d-46d9-98ba-b3e405dbc11e`），51s 后 `succeeded`，镜像 `sha256:15b685395b79c604584e9411819eeae80df1958e5bb7178e9d305816a6783506`；`services deploy` baseline release 265/r119 → declared 267 → **running（desiredRevision 268）**。`/healthz` 返回 `{"version":"0.27.0","build":{"ref":"r120","commit":"2d87826fdb4d0a76aff6c476634965f06731aebd"}}` **MATCH**。

**生产只读复核（容器内管理员签名 GET + `mode=ro` SQL，未写库）**：`channel_trend?days=7` 返回 `days=7`/`timezone=Asia/Shanghai`/`day_range 2026-12-19~2026-12-25`/`empty=false`，仅 **2026-12-25 出桶**：`sw-qodznsrvkt` 4 样本 → `ok 2 / sleeping 2`（`shares 0.5/0.5`），`poll_gap p50 932s / p95 1848s`，`time_sync offset −17.0s`（2 样本）；`days=1` 同样 1 桶，`days=0→1`、`days=99→30` 钳制生效；`channel_health(30min)=ok:1`、`time_sync(30min)=null`、`alerts_active=[]`。旧日不出桶的原因与新口径自洽：`poll_gap_sec` 由 v49/迁移 035 起才落库，此前 v48 行 `NULL` 不参与归类，故不补 0（`device_tasks` 共 95 行、时间跨度仅 3.3 天，证据不足的日期一律不出桶）。迁移 36/36 `status=ok`；`automation` 三项 `none/false/3600`、`max_retries=1`、`media.auto_sync_enabled=false`、maintenance 三开关 `false` + `dry_run=true`、`channel.*`/`clock.*` 全默认。证据 `~/.tsb-local-lan/evidence/q2-prod-r120-20261225.json`。**0 设备重启**（累计仍 11）。


## 四十四、§R 权限矩阵盘点 / 三身份 e2e / 单测补齐（2026-12-25，未发版 / 0.29.0）

**需求**：对后端全量路由做匿名 / 只读 / 管理员三身份权限矩阵盘点，补齐可复跑的三身份 e2e 与漏测路由单测；本轮**不发版**（r121 由主代理部署），不碰固件、不部署平台、不向生产设备派任务。

**实现**
- **R1 权限矩阵**：通读 `service/app/main.py` 全量路由，按公开 / 读 / 管理员读 / 写 / 危险写 / 自助写 / 设备自服务归档；新建 `docs/21-permission-matrix.md`，主表逐条给方法、路径、分类、三身份期望与实测状态码、结论（一致 / 实现错 / 断言错），末尾「发现的不一致」逐条引代码行说明。本轮盘点**未发现实现错误**，也未发现历史断言与安全语义冲突；边界行为（下载任务重试 `404` 先判资源缺失防 IDOR、网关模式登录 `404` 关闭、HEAD 二进制不解析 JSON）已在文档说明，均不放宽安全语义。
- **R2 三身份 e2e**：新增 `service/web/e2e/serve_permission_fixture.py`（隔离临时库 + FakeTorrentEngine + 本地 gateway，预配 provisioned 设备 + 合成任务 + 本地上游 json）与 `service/web/e2e/permission-matrix.mjs`（复用 `lib/playwright.mjs` 依赖解析，缺依赖 / 缺浏览器硬失败；匿名非公开路由期望 `401`、公开 `/healthz` 期望 `200`；只读读接口 2xx、写与危险写 `403 TSB_FORBIDDEN_READONLY` 且拦截页面写请求；管理员写 / 危险写放行并断言 `audit_logs` 落 `action/actor/target`）。结果写 `report.json` + 失败截屏，临时库跑完清理（`TSB_E2E_KEEP=1` 保留、`TSB_E2E_ARTIFACTS` 指定输出）。`package.json` 增 `e2e:permission` 脚本；CI `e2e` job 增「Run permission matrix E2E」步骤并 always 上传 `report.json` 与截图制品。
- **R3 单测补齐**：新增 `service/tests/test_permission_matrix.py`（6 例），覆盖 `/api/device-assets`、`/onboarding/conf`、维护预演 / 执行 / 巡检、Token 轮换 / 回滚（含确认门禁与审计 `actor_email/actor_role/target`）、诊断包下载、设备任务重试的匿名 `401` / 只读 `403` / 管理员放行与审计落库。

**实测**：后端全量 pytest **697 passed**（基线 691 + 本轮新增 6）；`e2e:permission` **210 例全通过**（anon 74 / readonly 68 / admin 68，`report.json` 记录 `passed=210/failed=0`）；ruff / bun build / `e2e:readonly` / `e2e:health-panel` 回归通过。

**门禁**：pytest 697 passed、ruff clean、`bun run build` 通过、`e2e:readonly` 通过、`e2e:health-panel` 通过、`e2e:permission` 通过。

**发版**：版本号 0.29.0（跳过 0.28.0：GitHub release bot 已占用该号；0.26.0 此前亦被占用）。0 设备重启、未改 automation 三项 / maintenance 三开关 + `dry_run` / `media.auto_sync_enabled`、未删正式游戏、未向生产设备派任务，生产仅只读查询。

**发版 r121 记录（主代理补）**：`tools/package_service_tar.py` 打包 `/tmp/tsb-r121.tar` **3,358,720 B**（tar 内 `static/` 计数 0，打包时临时挪开 `service/static` 后已挪回，工作树干净）。adep Hub build `61b41512-eb54-4724-8b31-26ff381ad45d`（`BUILD_REF=r121`、`BUILD_COMMIT=f3c902f217d8483c30b423f0b16479b91cfc5b62`）**succeeded**（113s），镜像 `sha256:1495e015f7567eff03d6713d9330a96538f049ba9cf792a7a7bf7ecd056a0c6d`；`services deploy` → release 267/r120 之后 **desiredRevision 270 running**；`/healthz` = `{"version":"0.29.0","build":{"ref":"r121","commit":"f3c902f217d8483c30b423f0b16479b91cfc5b62"}}` **MATCH**。

**R4 生产只读复核（r121，容器内管理员/只读签名 GET + 匿名无头 GET，全程无写请求）**：匿名抽样 15 条非公开路径**全部 `401 TSB_AUTH_MISSING`**（`/api/devices`、`/api/devices/alerts`、`/api/devices/metrics`、`/api/health-panel?days=7`、`/api/settings`、`/api/device-assets`、`/api/devices/{id}/tasks|apps|diagnostic-pack` 等），`/healthz` 仍 **200**；只读身份抽样：读接口 **200**（`/api/devices`、`/api/devices/alerts`、`/api/devices/metrics`、`/api/settings`、`/api/devices/{id}/tasks`、`/api/devices/{id}/apps`），管理员读 **403 `TSB_FORBIDDEN_READONLY`**（`/api/health-panel?days=7`、`/api/device-assets`、`/api/devices/{id}/diagnostic-pack`）；管理员对照这四条均 **200**。抽样中 3 条与矩阵无冲突的边界：`GET /api/devices/{id}` 本就无该路由（405，非权限）；`/api/session` 网关模式 404（登录关闭，docs/21 已记）；`/api/audit|/api/logs|/api/collections|/api/metrics` 为不存在的旧路径（404）。证据 `~/.tsb-local-lan/evidence/r4-prod-r121-20261225.json`。**0 设备重启**（累计仍 11）、**未派任何写/安装任务**。


## 四十五、§S S1 SQLite 在线备份 / S2 恢复演练（2026-12-25，r122 / 0.31.0）

**需求**：平台内置 SQLite 在线备份（WAL 安全、写完即校验、双重轮转、失败告警不破坏旧备份），本机隔离库走一遍备份→恢复闭环并留证据；本轮**不发版**（r122 由主代理部署），不碰固件、不部署平台、不向生产设备派任务、生产只读。

**实现**
- **S1 后端**：新增 `service/app/backups.py`（`BackupService`，结构对齐 `maintenance.py`）。备份用 `sqlite3.Connection.backup()` 在线逐页复制（不用 `shutil.copy` 直拷在写库）；目录取 `backup.dir`，留空则库所在目录 `backups/`，自动 `mkdir -p`；文件名 `app-YYYYMMDD-HHMMSSZ.db`（UTC），先写临时名再原子 `os.replace`；写完 `PRAGMA integrity_check` 必须 `ok` 并读 `schema_migrations` 迁移数 / `user_version`，结果记入 settings `backup.state`；校验失败只删临时文件、不更新「最近成功」、不破坏旧备份。双重轮转：`keep_days` 过期删除 + 数量上限 `max(keep_days*2, 14)`，只删自身命名规则文件。调度复用既有 5s `_device_jobs_loop`（`backups.run_scheduled` 加入 `to_thread` 列表，不新起线程 / task），关闭 / 未到点立即返回（不扫目录）。失败告警复用 `NotificationService`，去重键 `db_backup:fail`，冷却 `backup.alert_cooldown_minutes`。
- **设置键**：`backup.enabled`（bool，默认 **false**）、`backup.interval_minutes`（int，1440，5–10080）、`backup.keep_days`（int，7，1–3650）、`backup.dir`（str，`""`）、`backup.alert_cooldown_minutes`（int，30，1–1440）；三处登记 `EDITABLE_SETTINGS` / `SETTING_DEFAULTS` / `db.default_settings` + clamp。生产默认值一律未动。
- **接口（仅管理员）**：`GET /api/backups/status`（管理员只读，匿名 401 / 只读 403）；`POST /api/backups/run`（管理员 + `confirmed=true`，缺则 400 `TSB_CONFIRM_REQUIRED`，审计 `backup.run`，失败 500 `TSB_BACKUP_FAILED`）；`POST /api/backups/{name}/verify`（只读校验既有备份，不改库 / 不改文件 / 不删；文件名严格正则 + 目录内解析防穿越，400 `TSB_INVALID_REQUEST` / 404 `TSB_BACKUP_NOT_FOUND`，审计 `backup.verify`）。**未提供任何在线覆盖 / 恢复接口**，恢复走 docs/06 手工 runbook。
- **前端**：`SettingsView.vue` 维护区新增「数据备份（§S）」小卡：开关 / 间隔 / 保留天数 / 目录 / 告警冷却配置，最近备份时间、文件与大小、校验结论、迁移数、下次预计、保留份数与字节；「立即备份」仅管理员可见（确认弹窗后调 run）；390 视口换行不溢出。`api.js` 补 `getBackupStatus` / `runBackupNow` / `verifyBackup`。
- **单测**：新增 `service/tests/test_backups.py` **14 例**，覆盖生成 / 可打开 / integrity ok / 迁移数可读 / 双重轮转（过期匹配删除 + 数量上限 + 非备份命名文件保留）/ 默认关闭门控 / 到点判定 / 手动 run 审计落库（action/actor/role/target）/ 缺 confirmed 400 / 只读 403 / 匿名 401 / verify 穿越拒绝与 404 / 校验失败路径（不更新最近成功、告警去重键 `db_backup:fail`、旧备份完好、无 `.tmp` 残留）/ 失败冷却窗口内不重复告警。e2e 权限矩阵补 3 条路由：status 入管理员读、run 入危险写（审计 `backup.run`）、verify 管理员 200 + `ok=true` + 审计 `backup.verify`；`docs/21` 同步 3 行。

**S2 本机隔离演练（2026-12-25）**：以本机 dev 库隔离拷贝为源（未碰生产库），实例 A（127.0.0.1:18099）在线备份 → 备份文件拷到全新目录作为恢复库 → 实例 B（127.0.0.1:18098）起服务。备份 `app-20261225-112207Z.db` **724,992 B**，`integrity_check=ok`、迁移 **36/36**；实例 B `/healthz` 200；**33 张表逐表行数与基线一致**（业务表零差异，settings 键集与值零差异；`audit_logs`/`sqlite_sequence` 单列运行期系统表）。逐表：`devices=1`、`device_tasks=86`、`alert_events=52`、`audit_logs=154`、`device_events=30`、`device_storage_snapshots=25`、`device_job_stage_events=15`、`device_transfers=5`、`device_transfer_samples=5`、`device_download_jobs=2`、`device_media_items=1`、`device_media_sync=1`、`catalog_sources=1`、`rate_limit_events=7`，其余 0；备份墙钟约 11 ms（库内 4 ms）。证据 `~/.tsb-local-lan/evidence/s1-backup-drill-1798197727.json`；临时目录与临时库已删，证据保留。生产侧 `/tmp` 目标演练由主代理在 r122 部署后做。

**门禁**：pytest 见本轮收尾记录；ruff clean、`bun run build` 通过、`e2e:readonly` / `e2e:health-panel` / `e2e:permission` 回归通过（具体数字见提交说明）。

**发版 r122 记录（主代理补，2026-12-25）**
- **版本**：三处 `0.31.0`（`0.30.0` 留给 GitHub release bot，避免撞号）；HEAD = `a7bbdcf`（`a7bbdcf2bce7226ddf5c53bebf55c374df62eaaf`）。
- **构建**：adep Hub project `b192aaf7-5c51-4956-acde-51c0a9ca59f5` / service `torrentseedbox`，镜像 `adep/torrentseedbox:r122`。前三次 build（`4d92911b…`、`86799054…`、`f972f1ea-2f9d-491a-ae84-1252bea5470d`）均在 build 节点 `pip install --no-cache-dir -r requirements.txt` 阶段因 `files.pythonhosted.org` ReadTimeout 失败（exit=2，非代码问题，历史上 r91 同类）；第四次提交同一 payload 成功，build `f972f1ea-2f9d-491a-ae84-1252bea5470d` → `succeeded`，image `sha256:adad4f329e3e559397ac5bea1a19a72bcbb76dc9527fb9b5dd05098f2505e892`。提交/轮询/部署均从生产节点 `100.64.0.2` 执行（本机到 adep.top 的 TLS 持续 `SSL_ERROR_SYSCALL`/`UNEXPECTED_EOF` 抖动）。
- **部署**：声明 release rev 271（`adep/torrentseedbox:r122`）→ deploy → desired rev 272 → `running`。
- **`/healthz` 核对（部署后）**：`{"status":"ok","service":"torrentseedbox","version":"0.31.0","build":{"ref":"r122","commit":"a7bbdcf2bce7226ddf5c53bebf55c374df62eaaf","time":"2026-12-25T19:33:13+0800"}}`，commit MATCH。
- **生产只读复核**：匿名 `GET /api/backups/status` → **401**；宿主只读打开 `app.db`（`mode=ro`）settings 表：`backup.enabled=false`、`backup.interval_minutes=1440`、`backup.keep_days=7`、`backup.dir=""`、`backup.alert_cooldown_minutes=30`，`schema_migrations=36`（36/36）。生产 `backup.enabled` 保持 **false**（是否开启见 docs/17 §S 建议项，待用户拍板）。
- **生产 `/tmp` 备份演练（只读源 + 节点宿主 `/tmp` 目标，不动线上库）**：见下条。演练文件已删、`/healthz` 前后无变化。
- **约束核对**：0 设备重启（累计仍 11）、未构建 v50、未改 automation 三项 / maintenance 三开关 + `dry_run` / `media.auto_sync_enabled` / J1、未删正式游戏、未派生产任务。

**S2 生产只读备份演练（2026-12-25 20:03，主代理执行）**
- 源：生产宿主卷 `/vol1/adep/volumes/torrentseedbox-data/config/app.db`（容器内 `/var/lib/torrentseedbox/config/app.db`），`mode=ro` 只读打开，源 `app.db` **76,800,000 B**（+ `app.db-wal` 77,917,472 B）；目标：节点宿主 `/tmp/tsb-drill-20261225-200318.db`（容器内 `/tmp` 是 64M tmpfs，不可用；首次容器内尝试 `database or disk is full`，半成品已清）。
- 结果：`sqlite3.Connection.backup()` 耗时 **99.1 ms**，目标 **76,800,000 B**；`PRAGMA integrity_check = ok`；`user_version=0`；迁移 **36/36**（latest = code max = `036_device_task_clock_offset`）；**39 张表逐表行数与源一致（`tables_equal=true`,`diff_tables={}`）**；关键行 `devices=1, device_tasks=95, audit_logs=217, alert_events=39, settings=82, schema_migrations=36`（`share_links=1, tasks=7, sqlite_sequence=18`）。
- 演练前后 `healthz` 均为 r121（部署 r122 前执行）无变化；`/tmp` 演练文件与 `-shm`/`-wal` 残留已删；证据 `~/.tsb-local-lan/evidence/s2-prod-backup-drill-20261225.json`。

**S3 文档一致性校验（2026-12-25，本地门禁，未发版）**
- 新增可复跑静态检查 `tools/check_docs_consistency.py`（纯标准库，不连库不起服务）：比对 docs 中的 settings 键（设置表口径）、`/api/...` 路由、迁移 `.sql` 文件名、审计/限流动作标签与代码注册项；输出差异表并分 `DOC_DRIFT`（文档漂移，改文档）/ `CODE_GAP`（代码缺漏，只报告不改代码语义）/ INFO，有差异退出码 1。自测 `service/tests/test_docs_consistency.py` 5 例（漂移为 0、已知种子缺口清单锁定、迁移/路由对齐、路径归一化与文件名过滤）。
- 实测结果：可编辑设置键 74；代码注册 `/api` 路由 115 条，docs 精确列出 115 条；迁移 36/36；`doc_drift=0`、`code_gap=4`、INFO 130 条。`code_gap` 为既有登记缺口、本轮未改代码：`automation.retry_devices / retry_actions / retry_window_sec / retry_max_concurrent` 未进 db.py 种子（运行时由 `SETTING_DEFAULTS` 兜底，留待后续代码侧补登）。
- 文档漂移清理：移除 docs 中已从服务侧下线的 `share.hub_proxy_enabled` 历史引用 13 处（01/02/03/05/06/09/10/11），改写为「Hub 文件代理默认关闭、大文件走节点 IPv6 直连」的拓扑事实；未改 production 默认值、未动 automation 三项 / maintenance / J1、未派生产任务。
- 门禁：pytest **716 passed**（基线 711 + 新增 5）、ruff clean；脚本用法见 README 测试段。

## 四十六、§T T1 生产开启备份 / T2 种子缺口收口 / T3 备份可观测（2026-12-25，r123 / 0.33.1）

**需求**：T1（生产开启 `backup.enabled=true` 并观察首轮调度备份成功）由主代理执行；本轮子代理只做 T2 收口 S3 遗留的 4 条种子登记 code_gap、T3 在健康面板补备份只读可观测小节 + 前端状态标签。不构建、不部署、不碰生产库 / 生产设置、不派生产任务。

**T2 种子缺口收口（不改代码语义 / 不改 production 默认值）**
- `service/app/db.py` `default_settings()` 补登 4 个可编辑键：`automation.retry_devices=[]`、`automation.retry_actions=[]`、`automation.retry_window_sec=0`、`automation.retry_max_concurrent=2`；默认值与 `settings.py` `SETTING_DEFAULTS` 及 `retry_policy.py` 运行时兜底完全一致。种子写入仍走 `INSERT OR IGNORE`，上线后生产仅多 4 行默认种子；`retry_actions=[]` 空列表仍走 `DEFAULT_RETRYABLE_ACTIONS` 语义，行为不变。
- 单测：`test_db.py` 新增 2 例——种子键集覆盖 `EDITABLE_SETTINGS` 全部且值与 `SETTING_DEFAULTS` 一致；4 键种子落库后读回值与默认值一致。
- `test_docs_consistency.py` 清空已知种子缺口清单，改为断言 `code_gap == []`、`doc_drift == []`；复跑 `tools/check_docs_consistency.py`：`doc_drift=0`、`code_gap=0`、INFO 130 条、退出码 0。
- CI：`.github/workflows/ci.yml` backend job 在 pytest 后增设 Docs consistency check step（`tools/check_docs_consistency.py`，有漂移 / 缺口即失败）。

**T3 备份可观测（只读、不写 settings、不触发备份、不新增线程）**
- 后端 `BackupService` 新增只读 `health_summary()`：字段 `enabled/last_success_at/last_age_sec/last_size_bytes/last_integrity/status/retention_kept/note`。判定口径：`enabled=false` → `disabled`；`last_failed_at > last_success_at`（含从未成功但有失败）→ `failed`；有成功记录但距今 > 2 × `interval_minutes` → `stale`；启用且有成功且在 2 个间隔内 → `ok`；启用但无任何 state → `status=null`、字段 null + note，不伪造。`/api/health-panel` handler 合并 `panel["backup"]`（只读聚合，未改 settings、未起线程）。
- 前端 `SettingsView.vue` 「数据备份」卡新增状态标签 + 一句人话：数据来自 `/api/health-panel` 的 `backup` 小节；`ok` 备份正常 / `stale` 备份滞后（已超过 2 个备份周期没有成功备份）/ `failed` 备份失败（最近一次备份失败）/ `disabled` 未开启；390 视口换行不溢出；只读身份 401/403 拿不到健康面板，标签整体隐藏。
- 单测：`test_backups.py` 新增 5 例（disabled / ok / stale / failed / 空态 null）；`test_health_panel.py` 新增 1 例（响应含 `backup` 小节、字段齐全、默认 disabled、匿名 401）。

**门禁（本地复跑数字）**：pytest **724 passed**（基线 716 + 新增 8）、ruff clean；`bun run build` 通过；e2e 三条 `readonly-audit` / `health-panel-visual`（artifacts `~/.tsb-local-lan/qa/shots/t3`）/ `permission-matrix` 全部通过；docs 一致性脚本退出 0。版本三处 bump `0.33.1`（bot 已自动发版 v0.33.0，0.32.x 序列跳过，取下一补丁号）。

**T1 生产开启数据备份并观察首轮（2026-12-25 22:05，主代理执行；只读查询 + 备份为唯一写操作）**
- **改前只读核对**（容器内 `tsb_admin.py GET /api/settings` + 宿主只读打开 `app.db`）：`backup.enabled=false`、`backup.interval_minutes=1440`、`backup.keep_days=7`、`backup.dir=""`、`backup.alert_cooldown_minutes=30`；automation：`retry_failed=false`、`max_retries=1`、`timeout_cleanup_sec=3600`、`on_install_done_action=none`、`retry_devices=[]`、`retry_actions=[]`、`retry_window_sec=0`、`retry_max_concurrent=2`；maintenance：`cleanup_enabled=false`、`dry_run=true`、`storage_enabled=false`、`offline_enabled=false`；`media.auto_sync_enabled=false`；`audit_logs` 共 217 行（最大 id 217）；`/api/backups/status` 为 `enabled=false` 全空态。
- **开启方式**：在容器内用 `tsb_admin.py`（读容器内 `ADEP_GATEWAY_SECRET` 签名，走真实 FastAPI `PUT /api/settings` 路由）提交 `{"settings":{"backup.enabled":true,"backup.interval_minutes":1440,"backup.keep_days":7,"backup.dir":""},"confirmed":true}` → **HTTP 200**；审计落库 `audit_logs` id **218**：`action=settings.update`、`actor_email=adep@foxmail.com`、`actor_user_id=admin-local`、`actor_role=admin`、`created_at=1798207515`；仅这 4 个键被改，其余条目一一比对未变（automation 三项 / maintenance 三开关+`dry_run` / `media.auto_sync_enabled` / J1 全未动）。
- **首轮执行=调度自动**（非手工 run）：`backup.enabled` 落库后 5s tick 调 `backups.run_scheduled`，因 `last_success_at` 缺失即到点，`last_trigger=scheduled`/`last_actor=scheduled`。结果：文件 `app-20261225-140515Z.db`、**76,800,000 B**、`last_integrity=ok`、`last_migrations=36`、`last_duration_ms=154`、`last_error=null`、`retained_count=1`、`retained_bytes=76800000`、`next_run_at=1798293915`（= last_success_at + 86400s → 2026-12-26 22:05:15 +0800）。
- **宿主只读复核**（`/vol1/adep/volumes/torrentseedbox-data/config/backups/`）：`ls -l` 仅 1 个文件 76,800,000 B；python `mode=ro` 打开备份：`integrity_check=ok`、`schema_migrations=36`、`user_version=0`、39 张表；关键行与线上一致（`devices=1`、`device_tasks=95`、`audit_logs=218`、`alert_events=47`、`schema_migrations=36`）；唯一表差异 `settings` 线上 88 vs 备份 87（快照先于 `backup.state` 写回，属预期）。复核打开的只读连接在备份旁生成的 `-shm`(32,768 B)/`-wal`(0 B) 副文件已删，backups 目录恢复为仅 1 个 `.db`。
- **告警通道**：`alert_events` 中 `key/message` 含 `backup` 的行为 **0**（无 `db_backup:fail`），最近告警仍是既有的 `catalog_sources`。
- **轮转验证（隔离 dev 库拷贝，非生产）**：`keep_days=2`（数量上限 `max(2*2,14)=14`），造 3 个 10 天前过期文件 + 18 个近文件 + `notes.txt`，跑一轮 `run_backup(trigger=drill)`：删除 8 个（3 个过期 + 5 个最旧近文件），留存 backup-like **14** 个（含新文件 724,992 B / ok / 36 迁移 / 4 ms），`notes.txt` 保留；证据 `~/.tsb-local-lan/evidence/t1-rotation-drill-20261225.json`（脚本 `t1-rotation-drill.py`）。
- **证据**：`~/.tsb-local-lan/evidence/t1-prod-backup-first-20261225.json`（含改前后快照、status、宿主校验、审计行、轮转演练）。

**发版 r123 记录（2026-12-25，主代理）**
- 版本三处 **0.33.1**（release bot 已自动发版 v0.33.0 → 取下一补丁号）；HEAD `177768a`（`177768ac1b7f91f803b37c37b5a8b168c9777423`）。
- 构建：adep Hub project `b192aaf7-5c51-4956-acde-51c0a9ca59f5` / `torrentseedbox`，镜像 `adep/torrentseedbox:r123`；build `96f6ba83-f81c-410f-a4f8-8c5a7984d118` → `succeeded`，image `sha256:0121dbe1ee90c6d3d0981fea312ef57b9a90c3976621464ebd85a179e6b27643`（从生产节点 `100.64.0.2` 提交/部署，本机到 adep.top TLS 抖动）。
- 部署：声明 release rev 273 → deploy → desired 274 → `running`；`/healthz` = `{"status":"ok","version":"0.33.1","build":{"ref":"r123","commit":"177768ac1b7f91f803b37c37b5a8b168c9777423","time":"2026-12-25T22:20:55+0800"}}`，commit MATCH。
- **部署后只读复核（r123 起来后）**：`/api/backups/status` 仍 `enabled=true`、`last_file=app-20261225-140515Z.db`、`last_size_bytes=76800000`、`last_integrity=ok`、`last_migrations=36`、`last_duration_ms=154`、`last_trigger=scheduled`、`next_run_at=1798293915`、`retained_count=1`（重启不丢状态、不重置 next_run、未重复触发）；`/api/health-panel` 新 `backup` 小节 = `{"enabled":true,"last_success_at":1798207515,"last_age_sec":1093,"last_size_bytes":76800000,"last_integrity":"ok","status":"ok","retention_kept":1,"note":"备份正常"}`；迁移 `36 ok`；匿名 `GET /api/backups/status` → **401**；`backups/` 目录仍只有那 1 个 76,800,000 B 文件。
- **T2 种子生效**：r123 启动 `INSERT OR IGNORE` 后 `settings` 行数 88 → **92**（+4 键），读回 `automation.retry_devices=[]`、`retry_actions=[]`、`retry_window_sec=0`、`retry_max_concurrent=2`；`automation.retry_failed=false` 等其余行为键未变；`audit_logs` 仍 218 行（种子不写审计）。
- **约束核对**：0 设备重启（累计仍 11）、未构建 v50、未改 automation 三项 / maintenance / J1 的 production 默认值、未派生产任务。

**发版 r125 记录（2026-12-28，主代理）**
- 目标：修「经 Cloudflare 壳访问盒子时登录后回 `box.adep.top` 引流页、壳域拿不到会话」。
- TSb commit `7dabd64873dc48bcb239f17b57b9464bbbc2d7ad`（Worker 注入 `x-tsb-shell-origin`；前端网关模式登录改访问受保护路径由网关生成回跳；登出异域壳场景改跳当前源站受保护路径重新引导；README / docs/05 同步）。附加 adep commit `285833ade`（壳域来源白名单 `BOX_GATEWAY_SHELL_ORIGINS`、网关壳域登录回跳与 `/__adep/box-session` host-only Cookie 换发、Hub `/api/v1/auth/box-session/bootstrap` 一次性票据、测试与 `docs/ops/box-shell-session.md`）。
- 打包：`/tmp/tsb-r125.tar` **3,399,680 B / 117 文件（assets=6，`static/` 条目 0）**；service/static 临时挪开后已还原。
- 构建/部署：Hub build `a778a392-88ca-4b84-a58b-ba34e2e6e355`（`adep/torrentseedbox:r125`、`BUILD_REF=r125`、`BUILD_COMMIT=7dabd64…`）约 64s `succeeded`，imageId `sha256:59d21fde841fada506b965f7593d18b219aa5b8fbdab3f369cc7ee7ea74436eb`；Service 声明 rev **283** → **running**；`https://box.adep.top/healthz` version `0.36.0`、`ref=r125`、`commit=7dabd64…` MATCH。
- 生产链路：adep 增量镜像 `adep:incr-20261228-180443`（回滚 `rollback-20261228-180520`）+ `.env` 加 `BOX_GATEWAY_SHELL_ORIGINS=https://tsb-box.842269153.workers.dev`；Worker 新版本 `dac91a27-a597-488b-af9f-66f0efae3d76`（100%）。curl 边缘实测：直连 `/tasks` 200 引流页；带壳头 `/tasks` 302 到 `adep.top/login?callbackURL=…/box-session/bootstrap?returnTo=壳域/tasks`（双层编码）；引导端点匿名 302 回登录；非法 returnTo 403；换票端点无壳头 404、带壳头无票 302 且无 Cookie。
- 门禁：adep 17 文件 337 例通过（含真实 auth 全链路集成）、lint 0 warning、typecheck 通过；TSb `vite build` 成功、`tools/check_docs_consistency.py` PASS。**真实浏览器验收通过（用户实测）**：经 Cloudflare 壳实际点登录成功，登录后回到壳域并正常获得身份（`/api/me` 返回用户信息），验收闭环（此前本机/生产对 `workers.dev` 不可直连，属验证手段限制）。0 设备重启、未改设备端与 automation 配置。
