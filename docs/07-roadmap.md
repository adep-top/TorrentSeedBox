# 07 里程碑与验收（v2）

> 旧版 M0–M4（Mac mini 单机 Python/FastAPI 路线）已被下方 Phase 0–3 取代；TorrentSeedBox Service 的业务功能仍沿用原 M1–M4 的功能拆解，但纳入 Phase 1 的 Service 里程碑中实现。**Phase 0 已于 2026-12-18 完成（结论：调整后 Go）**；Phase 1 前置项已基本落地（16881 安全组实测可达、路由器动态 IPv6 放行已安装、Gitea 上游镜像已发布、`*.jajabjbj.top` 证书已续期至 2027-03-18；`adep.top` 续期权限待补），Phase 1 编码进行中（1a 最小闭环「注册 + WSS + 心跳」、Agent Docker 适配与本地目录卷、Hub 侧 services 域、Agent 侧 desired-current 对账器、隧道 desired/current 对账闭环已落地，按可验证单元推进，见 1a 实施进度）。

## Phase 0：实测验证门（已完成，2026-12-18）

- 结果见 [11-phase0-validation.md](11-phase0-validation.md)：阿里云出方向 ~3.6 Mbps、入方向 ≥10 Mbps；家宽上行 ≥28.7 Mbps、下行 ≥100 Mbps（镜像）；IPv6 外部 TCP 入站验证通过但地址动态；NAS amd64、buildx 0.85 s、`/vol1` 可用 395 GB；Hub available 内存 ~596 MiB；GitHub raw/免费镜像不可用；`*.jajabjbj.top` 证书已过期；16881 安全组未放行。
- 定值：`ipv6_direct=true`（有条件，需路由器动态 IPv6 放行 + Agent 周期上报）；`ADEP_BT_RELAY_MAX_KBPS=1024`；`ADEP_BT_RELAY_MONTHLY_BUDGET_GB=100`；Hub 大文件分享代理默认关闭；数据根 `/vol1/adep`；复用现有 adep-app + 1Panel OpenResty。
- 前置项（详见 [11-phase0-validation.md](11-phase0-validation.md) §十）：安全组 `16881/tcp` 已放行并用临时监听实测可达；路由器动态 IPv6 放行已安装（`tsb_nas6` set + `TSB-NAS-*` 规则，外部 TCPLab 实测 18080/6881 open）；Gitea 上游镜像 `a/switch-game-collection` 已发布（`zh_hans` 整包 21,832,563 B，NAS 下载 0.23 s，git blob 与上游一致）；两张证书均于 2026-12-18 续期成功并外部验证（`*.jajabjbj.top` 18:02、`adep.top`/`*.adep.top` 18:34），有效期至 2027-03-18；`box.adep.top` 已解析到 Hub。Hub 资源检查已完成：available 内存约 656 MiB、根盘可用 9.2 GB、旧镜像约 7.5 GB 可回收、`adep-app` RSS 约 302 MiB。仍需：Agent 周期上报实现、真实地址变化/整机重启长期验证；任一 IPv6 条件未就绪时关闭 `ipv6_direct` 不阻塞其余 Phase 1。
- 临时测试规则、容器、监听均已清理；**Phase 1 编码已启动**（见 1a 实施进度）。

## Phase 1：Hub + 单 Agent 最小闭环（自用私有化）

目标：在阿里云 Hub + 家里 NAS Agent 上，通过平台完成 TorrentSeedBox 的构建、部署、访问、做种与分享的最小闭环；砍掉多节点调度、UDP 中转、通用 L4 端口池、计费、Service Bridge、K8s/Helm。

### 1a. adep 平台最小闭环

1. `packages/agent`（Docker 容器，amd64）：
   - 一次性令牌加入/节点注册、出站 WSS 隧道、心跳、资源与 IPv6 周期上报（地址变化检测）、断线退避重连。
   - Docker 适配（经 socket-proxy）：仅操作带 `adep.*` 标签的容器/卷/网络；创建/启动/停止/重启/删除 Service 容器；创建并使用 `adep-net`；按声明发布端口（实测 `[::]` 为 IPv6-only，需 LAN IPv4 时同时 `0.0.0.0` 双绑定）。
   - 本地目录 Volume（`/vol1/adep/volumes/<name>`）、用量统计、删除进回收目录。
   - 日志环形缓冲与按需拉取；desired/current 状态持久化与对账。
2. Hub 新域最小版：
   - `nodes`：加入令牌、节点列表/心跳/标签/在线状态、IPv6 地址更新。
   - `services` + `builds`：Service/Release/Instance/Ports 表、单节点部署与 reconcile、`build_jobs` 状态机。
   - `volumes`：创建/绑定/查询/删除。
3. Agent 端镜像构建：
   - 镜像内置 docker CLI + buildx；`build` 流接收源码 tar；`docker buildx build --load`；日志流式回传；超时/取消；构建缓存；Phase 1 构建 `linux/amd64`。
4. 隧道与入口（复用现有 1Panel OpenResty，不新增 Caddy）：
   - 隧道汇聚 + `http` 网关：`https://box.<域名>` 路由到 Service 8080；支持 Range/HEAD/304/WebSocket；不落 Hub 磁盘；**大文件分享代理默认关闭**，分享页/API 返回 IPv6 直连 URL。
   - 统一 Hub 登录与网关注入签名头；Service 端校验（与 1b 联调）。
   - BT TCP 固定端口中转（默认 `16881/tcp`）→ 隧道 `tcp` 流 → Service 6881；`max_kbps=1024` 与月预算 `100 GB`、开关、流量统计（安全组放行后验收）。
   - IPv6 直连：宿主 `6881/tcp+udp`（BT）与 `18080/tcp`（HTTP 公开路由）；**路由器动态 IPv6 放行已安装**（`/usr/sbin/tsb-nas6-sync` + S99 init + cron 每分钟维护 `tsb_nas6`，仅放行固定端口，不写死地址）；Phase 1 实现 Agent 周期上报默认路由接口地址并在变化时刷新分享直连 URL，真实前缀变化/重启长期验证；未就绪时 `ipv6_direct=false` 降级。
5. CLI/配置：Agent 加入/诊断命令，`adep services deploy/logs` 最小命令；配置段（nodes/services/tunnel/relay）与 `.env.example`；部署模板复用现有 `/opt/adep` 与 OpenResty。

### 1a 实施进度（按可验证单元）

- [x] **单元 A：Hub 侧 `nodes` 域**（adep `f9fe93fa`）——`nodes` / `node_join_tokens` / `node_events` 三表（SQLite+PG 迁移 0130/0113）、一次性加入令牌（`adep_jt_`，默认 30 分钟 TTL，只存 sha256）、Agent 注册（`adep_nk_` 节点密钥只存摘要）、心跳（Bearer 节点密钥，刷新状态/资源快照，cordoned/draining 不被改回 online，超时折算 offline）、节点列表/详情（不回传摘要）、审计事件；配置 `NODES_JOIN_TOKEN_TTL_S` / `NODES_HEARTBEAT_INTERVAL_S` / `NODES_HEARTBEAT_TIMEOUT_S`。自验证：nodes 域测试 7 passed、repo 契约与迁移测试通过、typecheck/lint/db:check-parity/validate:arch/validate:docs/docs-parity 通过；build 的 server/client 打包通过，nitro 复制静态资源因沙箱文件系统错误未完成；PG 契约未跑（无 PG 实例），repo.test.ts 既有 wechat-app-rewards 1 例失败（非本改动引入）。
- [x] **单元 B：WSS 隧道端点 + `packages/agent`**（adep `2e8d88f1`）——`@adep/agent` 包（`adep-agent join/run/help/version`）：`join` 读取一次性令牌文件（`--token-file`，不落日志）调用 `/api/v1/agent/register` 并把节点状态写入 `~/.config/adep-agent/state.json`（目录 0700、文件 0600、原子 rename）；`run` 读取状态建立出站 WSS（`/api/v1/agent/tunnel`，握手子协议携带 `adep.agent.v1` + `adep_nk_*` 节点密钥，亦支持 `Authorization: Bearer`，禁止 query 传密钥）→ `hello` → `welcome` → 周期 `heartbeat`/`heartbeat_ack`；`4401`/`4409` 终止不重连，其余断开按指数退避（1s 起、上限 60s）重连；主机快照（arch/os/cpu/内存/可选 labels/ipv6）。Hub 侧 `server/domains/nodes/tunnel.ts` 实现握手鉴权、同节点新连接替换旧连接（旧连接 4409）、帧解析与校验失败回 `error` 帧、`hello` nodeId 不匹配 4401、`closeAll` 在插件卸载时 1001 关闭；`ws.ts` 挂载 `/api/v1/agent/tunnel`（Bun-only，挂顶层 app，覆盖率排除同 `realtime/ws.ts`）；`@adep/types` 新增隧道帧类型；`scripts/build-package.ts` 支持纯 bin 包 agent（产物带 shebang、不产 d.ts）。自验证：nodes 域与 agent 包测试 8 files / 36 tests passed（含 `tunnel.bun-e2e.ts` 真实 WS 端到端：注册 → 连接 → online → heartbeat_ack → stop 断开 → 审计事件）；wiring/api-app/docs-parity/env-contract/migrate 回归 5 files / 33 tests passed；typecheck、lint、db:check-parity（145/145，本单元未改 schema）、validate:arch（23 门 0 违规）、validate:docs 通过；`build-package.ts agent` 产物 node 冒烟通过。未验证：全量 `pnpm run test` 与覆盖率阈值未重跑；`pnpm run build` 的 nitro 产物受沙箱文件系统错误未完成；PG 契约未跑（无 PG 实例）；真实 `docker compose run adep-agent join` 容器链路属后续单元。
- [x] **单元 C：Agent Docker 适配层**（adep `049340db`）——`packages/agent/src/docker/`：`client.ts` 为 socket-proxy 兼容的 Docker Engine API 最小 HTTP 客户端（`DOCKER_HOST` 支持 `unix://` 缺省 `/var/run/docker.sock` 与 `tcp://docker-proxy:2375`；路径不带版本前缀；HTTP 错误映射 `DockerApiError`；超时/连接失败/非法 JSON 明确报错；覆盖 ping/version、容器列表（label 过滤）/详情/创建/启动/停止/重启/删除、网络与卷操作）；`labels.ts` 约定 `adep.managed=true` / `adep.project` / `adep.service` / `adep.volume` / `adep.network` 与守卫（未托管抛 `AdepGuardError('ADEP_NOT_MANAGED')`，禁止调用方自定义任何 `adep.*` 保留标签）；`adapter.ts` 的 `DockerAdapter` 提供 `probe`/`collectDockerVersion`、`ensureNetwork`（确保 `adep-net`，已存在则复用含 compose 预建网络，新建打托管标签）、`createServiceContainer`（纯函数 `buildContainerCreateBody`：强制 `Privileged=false`、`CapDrop: ['ALL']`、`no-new-privileges:true`、只读根文件系统 + `/tmp` tmpfs、不设 PidMode/IpcMode/Devices/CapAdd、`NetworkMode` 白名单缺省 `adep-net` 禁 host/bridge/none/container:*、挂载只允许 `<dataRoot>/volumes/` 下（缺省 `/vol1/adep`，拒 `..` 穿越与相对路径）、禁止 root 用户、端口缺省 `[::]` 或显式 `['::','0.0.0.0']` 双绑定、`NanoCpus`/`Memory` 限额、重启策略白名单）、`start/stop/restart/removeServiceContainer` 前先 inspect 校验 `adep.managed=true`（未托管拒绝且零变更调用）、命名卷创建/列表/删除带标签守卫；`host.ts` 增加可选 `dockerVersion`，CLI 在 `join`/`run` 启动时经 `DOCKER_HOST` 尽力探测（2s 超时，失败仅告警），`ADEP_DATA_ROOT` 可覆盖数据根。自验证：agent 包 7 files / 65 tests passed（新增假 Unix socket Docker daemon 测试 45 例）；nodes 域 + agent 包 10 files / 82 tests passed；typecheck、lint、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（145/145，未改 schema）通过；`build-package.ts agent` 产物 node 冒烟通过。未验证：未连接真实 Docker Engine / docker-socket-proxy 与 NAS 实测（本机无 Docker 守护进程，全部基于假 Unix socket daemon）；全量 vitest 与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成。
- [x] **单元 D：本地目录卷管理**（adep `8e90308c`）——`packages/agent/src/volume/manager.ts` 的 `VolumeManager`：布局 `<dataRoot>/volumes/<name>/` 与 `<dataRoot>/trash/<name>-<YYYYMMDDTHHmmssZ>[-N]/`（缺省数据根 `/vol1/adep`，`ADEP_DATA_ROOT` 可覆盖）；卷名白名单 `^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$` 且解析后必须直接位于 `volumes/` 下；`createVolume` 幂等创建、`listVolumes` 只列合法卷目录并排序、`getUsage` 递归统计大小/文件数且用 `lstat` 不跟随软链、`deleteVolume` 默认 `rename` 进回收目录（同秒冲突追加序号，不直接 `rm -rf`）、`listTrash` 返回删除时间与用量、`cleanupTrash` 按保留期（缺省 7 天，可按调用覆盖）清理过期条目（目录名无时间戳退回 mtime）、`mountSpec` 生成可直接交给 `DockerAdapter.createServiceContainer` 的挂载声明；`VolumeError` 带 code（`ADEP_INVALID_VOLUME_NAME` / `ADEP_VOLUME_NOT_FOUND` / `ADEP_VOLUME_NOT_DIRECTORY` / `ADEP_VOLUME_IO` / `ADEP_INVALID_OPTION`）。自验证：agent 包 8 files / 78 tests passed（新增 volume-manager 13 例：卷名/时间戳、幂等创建、列表过滤、递归用量与软链不跟随、回收目录与同秒冲突、保留期边界清理、mtime 回退、mountSpec 与容器挂载声明联动）；typecheck、lint、validate:arch（23 门 0 违规）通过；`build-package.ts agent` 产物 node 冒烟通过。未验证：未在 NAS 真实数据根 `/vol1/adep` 运行（本机临时目录测试）；尚未接入隧道协议的卷操作命令；全量 vitest 未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成。
- [x] **单元 E：Hub 侧 `services` 域**（adep `da92f5f9`）——`services` / `service_releases` / `service_events` 三表（SQLite+PG 迁移 0131/0114，`db:check-parity` 148/148）：`services` 按项目内名称唯一（`services_project_name_unique`），保存 `desired_revision`、`current_release_id`、`placement_json`、`status`（`draft/deploying/running/failed/stopped`）；`service_releases` 不可变追加（`service_releases_service_revision_unique`），保存 `image_ref`/`image_digest`、`command`/`ports`/`volumes`/`resources`/`env`/`secret_refs`/`healthcheck` JSON 与 `restart_policy`；`service_events` 只追加（`declared` / `deploy_requested` / `rollback_requested`）。域服务 `server/domains/services/service.ts`：`declareService` 每次声明追加不可变 release 并推进 `desiredRevision`（不改当前部署指针/状态），白名单校验镜像/命令/端口（`exposure` 限 `hub_http` 要求 `protocol=http`、`ipv6_direct`、`bt_tcp_relay` 要求 `protocol=tcp`）/卷（非根绝对路径且不含 `..`）/资源/健康检查/重启策略/`env`（拒绝敏感键，敏感值走 `secretRefs`）/`placement`，数量上限 ports 32、volumes 16、env 64、secretRefs 32、command 64、labels 64；`deployRelease` 默认部署最新 release 或指定 `releaseId`（须属于该 Service），写 `currentReleaseId`、`status='deploying'`、`desiredRevision+1` 并记 `deploy_requested`；`rollbackService` 默认回滚到当前 release 的上一个 revision 或显式指定 `releaseId`（同当前 409 `SERVICES_ROLLBACK_NOOP`），记 `rollback_requested`；错误码 `SERVICES_INVALID_INPUT`(400) / `SERVICES_NOT_FOUND`(404) / `SERVICES_RELEASE_NOT_FOUND`(404) / `SERVICES_NO_RELEASE`(409) / `SERVICES_NOT_DEPLOYED`(409) / `SERVICES_NO_PREVIOUS_RELEASE`(409) / `SERVICES_ROLLBACK_NOOP`(409) / `SERVICES_INTERNAL`(500)。路由 6 条（`GET/PUT /api/v1/projects/:projectId/services[/:name]`、`GET .../releases`、`POST .../deploy`、`POST .../rollback`，读=项目成员、写=项目管理员，`docs:endpoints` 已重新生成 rest.md）；装配进 wiring/api-app/options，`ownership.md` 与 soft-delete-unique 账本（`services_project_name_unique`、`service_releases_service_revision_unique` 记 `no-rebuild`）已登记。自验证：services 域 9 tests passed（声明/校验 27+ 无效输入/deploy/rollback/路由闭环/鉴权/错误信封）；migrate 6 passed；repo 契约 services 3 passed；docs-parity/body-limit/env-contract 12 passed；wiring/api-app/nodes 隧道 7 files / 49 passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规，ledger=109）、validate:docs（0 错误 0 警告）、db:check-parity（148/148）、docs:endpoints、test:contracts 通过。未验证：尚未向 Agent 下发 reconcile（期望状态只落库）；未建 `service_instances`/`service_ports`/`volumes`/`builds` 表（后续单元）；全量 `pnpm run test` 与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例（仅类型同形+迁移数量一致）；`repo.test.ts` 既有 `wechat-app-rewards` 1 例失败（0129 迁移已移除 openid 唯一索引而测试仍断言冲突，与本次改动无关）。
- [x] **单元 F：Agent 侧 desired-current 对账器**（adep `44ac8600`）——`packages/types/src/agent-reconcile.ts` 定义共享期望/当前状态类型（`DesiredState`/`DesiredService` 对齐 Hub Release 字段、`AgentCurrentState`/`AgentServiceCurrentState` 状态 `running/stopped/created/failed/skipped/unknown`）；`labels.ts` 新增 `adep.release`/`adep.revision` 标签，`ServiceContainerSpec` 支持 `releaseId`/`revision`（写入容器标签用于识别漂移）。`packages/agent/src/reconcile/`：`desired.ts` 的 `validateDesiredState` 对隧道 JSON 做完整白名单校验并补齐缺省值（端口暴露组合、挂载路径非根绝对且不含 `..`、卷名/端口名/env 键/secretRefs/placement/healthcheck/command 及数量上限；非法抛 `ReconcileError('ADEP_INVALID_DESIRED')` 且零副作用）；`reconciler.ts` 的 `AgentReconciler.apply(desired)`：确保 `adep-net` → 创建缺失本地卷（只增不删，未声明卷保留不删）→ 确定性容器名 `adep-<service>`（超 63 字符截断附 service 名 sha256 前 8 位）→ 不存在则创建并启动、已存在按 `adep.release` 标签/镜像/容器名漂移则停删重建（`recreate`）、一致但未运行则 `start`、否则 `unchanged`；同 Service 重复托管容器只留同名并移除多余副本；孤儿回收移除不在期望状态中且带 project/service 标签的托管容器（无归属标签托管容器与未托管容器不动，空期望全部下线）；`placement.node`/`labels` 不匹配记 `skipped` 且不创建卷/容器；单 Service 失败隔离记 `failed`+`error` 不阻塞其他 Service；仅 `enabled` 且 `exposure=ipv6_direct` 的端口发布宿主 `[::]`（`hostPort=publicPort ?? containerPort`，http/tcp→tcp、udp→udp，`hub_http`/`bt_tcp_relay` 不发布）；网络/列表失败抛 `ADEP_RECONCILE_FAILED`；`current-state.ts` 将当前状态原子写入 `~/.config/adep-agent/current-state.json`（0600；缺失返回 null、非法抛 `ADEP_INVALID_CURRENT_STATE`）。测试辅助抽取 `__tests__/helpers/fake-docker-daemon.ts` 供适配层与对账测试共用。自验证：agent 包 9 files / 118 tests passed（新增 reconcile 40 例）；packages/types + nodes 隧道 + docs-parity 4 files / 28 passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（148/148，未改 schema）、`build-package.ts agent` + node 冒烟通过。未验证：对账器尚未接入隧道下行帧（Hub 下发 desired / Agent 回报 current 的协议扩展为下一单元）；`secretRefs` 仅结构校验未注入容器、`healthcheck` 未转 Docker 健康检查；未连接真实 Docker Engine/NAS（假 Unix socket daemon）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成。
- [x] **单元 G：隧道 desired/current 控制帧与 Hub 侧 reconcile 闭环**（adep `7d8ffe85`）——共享帧类型（`@adep/types`）：Hub→Agent `desired`（携带 `DesiredState`）、Agent→Hub `current_state`（`AgentCurrentState`）与 `reconcile_error`（code/message）。Hub 隧道核心 `server/domains/nodes/tunnel.ts`：`parseClientFrame` 校验 `current_state`（逐字段校验 services，status 白名单）与 `reconcile_error`；hub 新增 `setHandlers`（`onNodeReady`/`onCurrentState`/`onReconcileError`，回调抛错只记 warn）、`sendDesired(nodeId, desired)`（未连接/发送失败返回 false）、`connectedNodes()`；hello→welcome 后触发 `onNodeReady`。Hub services 域 `service.ts`：`buildDesiredState(projectId)` 仅取当前部署指针 Release（字段与 Release 对齐、按 serviceName 排序、revision 取已部署 desiredRevision 最大值，空则 0）；`applyReportedState(projectId, nodeId, state)` 仅接受与当前部署指针一致的 releaseId，更新状态（running/stopped/failed）并逐 Service 记 `reconcile_reported` 事件（过期/未知/其他项目计入 ignored）；`setOnDesiredChanged(handler)` 在 deploy/rollback 成功后触发（declare 不触发、回调抛错不阻塞）。组合根 `server/wiring.ts` 装配隧道回调 ↔ services 域（节点就绪下发 desired、收到 current_state 落库、期望变更向该项目已连接节点推送）。Agent 隧道客户端 `tunnel-client.ts` 新增 `onDesired` 选项：`desired` 帧入队串行对账，返回当前状态回传 `current_state`，抛错回传 `reconcile_error`（保留 code，缺省 `ADEP_RECONCILE_FAILED`）；Agent CLI `run` 装配 `VolumeManager` + `AgentReconciler`（当前状态快照写 `<state-file 目录>/current-state.json`，nodeName=节点名、labels 透传）并接入 `onDesired`。自验证：services 域 12 passed（新增 buildDesiredState / applyReportedState / onDesiredChanged 3 例）；nodes 隧道 13 passed；Bun 真实端到端 1 passed（hello/welcome → 空 desired → 声明并部署 → 推送含部署 Release 的 desired → Agent 回报 running → Hub Service 状态变 running 且记 reconcile_reported → 心跳 → 断开清理）；agent 包 9 files / 118 passed（tunnel-client 新增 4 例）；packages/types + wiring + api-app + docs-parity + migrate 10 files / 65 passed；typecheck、lint（0/0）、validate:arch（23 门 0 违规）、validate:docs、db:check-parity（148/148，未改 schema）、test:contracts、`build-package.ts agent` + node 冒烟通过。未验证：真实部署链路（Agent 对账器仍基于假 Unix socket Docker daemon，Bun e2e 用假对账回调不含真实 Docker/卷）；Hub 单节点假设（多节点回报同 Service 状态未做调度/收敛，属 Phase 2）；全量测试与覆盖率未重跑；`pnpm run build` nitro 产物受沙箱文件系统错误未完成；PG 契约无实例。
- [ ] 单元 H 及后续：Agent 镜像与 Dockerfile + compose 模板（真实 `docker compose run adep-agent join` 链路）/ buildx 构建流 / 隧道多路复用（http/tcp/build/logs/rpc/metrics 流）/ Hub 侧 service_instances·service_ports·volumes·builds 域 / HTTP 网关 / 日志环形缓冲 / BT 中转 / IPv6 周期上报等

### 1b. TorrentSeedBox Service MVP

- 骨架：FastAPI、配置加载、SQLite 初始化与迁移、网关签名校验（无独立登录）。
- 多上游目录：上游源 CRUD（URL/本地文件/镜像列表/语言/优先级/启停）、单源测试与同步、去重合并聚合 → 入库 → 搜索/筛选/分页接口；**Phase 1 主源使用已就绪的 Gitea 镜像**（`https://git.a.jajabjbj.top:6602/a/switch-game-collection/raw/branch/main/zh_hans/ZH_Hans_catalog.json` 与同目录 `catalog_diff.json`，NAS 整包 0.23 s），保留 `local_file` 与多上游能力；官方 GitHub raw 在 NAS 实测不可用。
- 目录发布：按语言导出 `ZH_Hans_catalog.json` 与 `catalog_diff.json`，ETag/304/HEAD，管理端可复制客户端配置地址；可另配 IPv6 直连目录地址。
- 引擎：libtorrent session 封装，添加 magnet、状态轮询、暂停/恢复/删除、下载完成自动做种、全局限速与端口/DHT 设置、fastresume 持久化与重启恢复。
- 数据管理与分享：存储统计、删除（保留/删除数据）、分享链接创建/撤销/过期/限次、文件列表、Range 断点续传、限速与流量统计（分享默认返回 IPv6 直连 URL；对应旧 M3；导入已有数据放 1b 后段/Phase 2）。
- 前端：Vue 3 SPA——目录浏览 `/games`、上游源、目录发布、任务、分享、设置；WebSocket 实时刷新；经 Hub 登录访问。
- 测试：目录解析/聚合、状态机、分享路径校验单测；小种子互传集成测试；镜像构建冒烟。

### 1c. 端到端验收（全部通过才算 Phase 1 完成）

1. 阿里云 Hub 在现有 `/opt/adep`/OpenResty 上启动、HTTPS 正常（`*.jajabjbj.top` 证书续期已恢复且有效期正常）；NAS 上 Agent（`/vol1/adep`）使用一次性令牌加入并显示 online；`docker-socket-proxy` 生效；Hub 扩展内存增量在预算内。
2. 从 Hub 控制台触发 TorrentSeedBox 构建：Agent 本地 buildx 构建成功（amd64），镜像/日志/digest 在 Hub 可见；构建过程不依赖公网不可达基础镜像。
3. 部署 Service：Volume 创建在 NAS `/vol1/adep/volumes/...`，容器启动健康；阿里云磁盘无明显增长（游戏数据只在 NAS）。
4. 浏览器经 `https://box.<域名>` 登录 Hub 后可使用 TorrentSeedBox；未登录访问 `/api/*` 返回 401/redirect；伪造 `X-Adep-*` 头无效；Hub 文件代理默认关闭。
5. 添加两个以上上游（至少一个为可用的 Gitea 镜像或 `local_file`，其中一个故意错误地址）互不影响完成聚合；中文目录同步成功；搜索并开始下载小体量种子；重启 Agent/Service 后任务与做种自动恢复。
6. 分享默认走 `http://[IPv6]:18080/s/...`：用 `curl -r` 经 IPv6 直连验证 206；经 Hub 分享页可拿到 `direct_urls`；带 `If-None-Match` 验证目录整包与 diff 304/200；撤销/过期分享返回 404/410；路径穿越请求被拒绝。
7. 经 TorrentShopNX 客户端填 `https://box.<域名>/catalog/zh_hans/ZH_Hans_catalog.json` 能拉取目录并触发增量更新（首次 ~48 s，第二次 304）。
8. BT 连通：外部经 `[NAS IPv6]:6881` TCP/UDP 直连可用（路由器动态放行已安装，TCP 外部探测已通过，UDP 待 Service 实测）；安全组 `16881/tcp` 已放行并实测端口可达，Phase 1 启动 relay 后 `<阿里云IP>:16881` 可中转至 Service 6881；中转限速 1024 kbps 与流量统计生效，超 100 GB 月预算自动拒绝新连接/可一键关闭；IPv6 条件未就绪时 `ipv6_direct` 可关闭且其余验收通过。
9. 断开 Hub（或停 Hub 容器）时 NAS 做种继续；恢复 Hub 后节点重连并对账；停掉 Agent 容器再启动，托管容器与做种恢复；NAS IPv6 地址变化后 Agent 上报与分享直连地址刷新（动态防火墙脚本更新，不写死地址）。
10. 安全抽查：Service 容器非 privileged、无 host network；Agent 容器未挂宿主机业务目录；secret/令牌未出现在日志与仓库；路由器只放行固定端口，默认拒绝其他入站。

## Phase 2：分布式与生产化增强

1. 多节点调度（标签、资源、亲和、cordon/drain）、多 Agent 扩容、离线对账增强。
2. 通用 L4 端口池与 UDP 中转（WSS 数据报封装，后续评估 QUIC）；IPv6 地址自动 DDNS/变化上报；端口可达性探测与告警。
3. Volume driver 增强（project quota、ZFS/btrfs 快照、扩容、回收站策略）、用量与快照恢复。
4. Service Bridge（项目 DB、realtime、secrets、日志、`service.invoke`）；指标面板与告警。
5. 计费/配额（节点资源、卷、Hub 中转流量限速与预算）、独立 `adep-hub-relay` 部署包。
6. 镜像分发增强：跨节点 `docker save/load` 或外部/自建 registry、rootless BuildKit/独立 buildkitd、构建出网白名单。
7. 导入已有数据做种完整实现；分享限速/密码/并发控制增强。
8. 安全加固：容器隔离选项（gVisor/Kata）、节点密钥自动轮换、审计、socket-proxy/权限进一步收敛。

验收：两个 NAS Agent 分别跑不同 Volume 的 Service 并正常调度；拔掉一个节点网络时其容器继续做种、恢复后对账；Volume 快照恢复；中转流量限额生效；UDP 中转在测试网络可用。

## Phase 3：平台化与体验

1. 多租户计费/配额与权限、管理员/普通用户角色。
2. Service 模板市场（TorrentSeedBox 一键模板：建卷、端口、HTTP 路由、节点选择）。
3. 独立大带宽 relay 安装包与文档；边缘节点 NAS 套件/安装脚本。
4. `adep export`/`adep serve` 支持 services/volumes 导出与本地运行。
5. 导出包与自托管形态完善；License/商业化能力（如需要）。
6. 多语言目录发布、RSS 自动订阅、上传量排行、移动端优化。

## 文档与决策跟踪

- 本轮评审与决策见 [10-review-and-decisions.md](10-review-and-decisions.md)。
- Phase 0 实测结果见 [11-phase0-validation.md](11-phase0-validation.md)（已回填）；Phase 1 参数已按实测更新（中转 1024 kbps / 100 GB、IPv6 有条件启用、大文件不走 Hub、数据根 `/vol1/adep`）。
- 当前状态：**Phase 0 已完成、前置项已落地；Phase 1 1a 编码进行中（Hub 侧 nodes 域、WSS 隧道 + adep-agent 包、Agent Docker 适配层、「注册 + WSS + 心跳」最小闭环、本地目录卷、Hub 侧 services 域（声明/不可变 Release/部署与回滚指针）、Agent 侧 desired-current 对账器、隧道 desired/current 对账闭环（含端到端验证）已落地，Agent 镜像/buildx/多路复用隧道/网关/日志缓冲/BT 中转/IPv6 周期上报等后续单元待续）。**