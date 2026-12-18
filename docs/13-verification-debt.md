# 13 验证债与清债清单

> 2026-12-19 审查建立。状态口径：`open` / `in_progress` / `done` / `exempt`。
> 1a 单元 A–R 的详细证据见 [12-implementation-progress.md](12-implementation-progress.md)。
> 清债结论必须写回本表与 `07-roadmap.md` 状态表；不允许只改 `[x]` 不改证据。

## 一、P0：1b 联调前必须清零（双线并行之平台线）

| ID | 债项 | 现状 / 证据 | 验收标准 | 到期点 | 状态 |
| --- | --- | --- | --- | --- | --- |
| D1 | 网关共享密钥注入 + 签名链路 | 2026-12-19 平台侧已实现（adep `ff510a8d`）：Hub `BOX_GATEWAY_SECRET` / `BOX_GATEWAY_SECRET_FILE` 与 Agent `ADEP_GATEWAY_SECRET` / `ADEP_GATEWAY_SECRET_FILE` 同值可配（文件不可读/为空启动 fail loud）；Agent 仅对 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 的 Service 注入同名 env（未知 ref 或缺密钥 → 该 Service 对账失败且不创建容器）；网关签名口径与 05 一致；6 files / 210 tests + typecheck/lint/validate 门禁通过。**剩余**：Service 侧签名校验（1b S1）。真实 NAS 注入冒烟已于 D3 通过（2026-12-19：部署 `smoke` Service 声明 `secretRefs: ["ADEP_GATEWAY_SECRET"]`，容器 `/info` 返回 `has_gateway_secret=true` 且长度 64，与 Agent secret 一致）。**2026-12-19 S1 真机联调闭环**：Hub 新项目 `torrentseedbox` 挂载 `box_gateway_secret`（owner 1001:1001 600，与 NAS `gateway_secret` 哈希一致）并配置 `BOX_GATEWAY_SERVICE`；真实 TSB 容器 `ADEP_GATEWAY_SECRET` 长度 64；`box.adep.top/api/me` 登录 200（含 query 签名，伪造头被剥离）；直连 `18080/api/me` 缺失/伪造/过期分别 401 `TSB_AUTH_MISSING`/`TSB_AUTH_BAD_SIGNATURE`/`TSB_AUTH_TIMESTAMP_INVALID`；单测 33 passed（见 12 1b 联调节） | ① Hub `BOX_GATEWAY_SECRET` 与 Agent `ADEP_GATEWAY_SECRET` 同值可配（env 或 secret 文件），缺失 fail loud；② Agent 仅对声明 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 的 Service 容器注入同名 env；③ Service 校验 Hub 签名（含时间窗），伪造/缺失返回 401；④ 签名口径与 `05-api-design.md` 一致；⑤ 单测 + 真实 NAS 容器注入冒烟 | 1b 联调前（M1） | done |
| D1b | 公开分享页资源可达 | 2026-12-19 平台侧已实现（adep `ff510a8d`）：`isBoxPublicPath` 放行 `/assets/*`、`/favicon.ico`（拒绝 `.`/`..`/反斜杠），网关对公开路由也注入 `X-Adep-Direct-Base` / `-Ts` / `-Signature`（节点有 IPv6 且 Release 声明启用 `ipv6_direct`+`http` 端口时）；06 已注明静态资源无敏感数据；单测覆盖公开/已登录/无 IPv6/非法地址分支。**剩余**：M1 独立分享页 HTML 与浏览器验证未登录 `/s/{token}` 完整渲染（1b S1）。**2026-12-19 S1 真机联调闭环**：未登录 `https://box.adep.top/s/tok_verify-1` 返回 200 独立 HTML（不引用 `/assets/*`），经网关注入直连基地址短签名后渲染 `data-mode="direct"` 的 IPv6 直连链接；直连 `18080/s/{token}` 回退相对链接（伪造 `X-Adep-Direct-*` 无效）；内置浏览器未登录打开该页已完成完整渲染验证（标题/令牌/直连提示/下载入口链接，截图与 DOM 快照一致） | M1 分享页用独立 HTML（不依赖 SPA assets）；若使用 SPA，则白名单加入 `/assets/*`（及 `/favicon.ico`）并在 06 安全设计注明静态资源无敏感数据；未登录打开 `/s/{token}` 可完整渲染 | M1 | done |
| D2 | Docker healthcheck + Service 生命周期 | 2026-12-19 平台侧已实现（adep `4d59ef9e`）：Agent 本地 HTTP 探活（`defaultHealthProbe`，2xx/3xx 健康；`reconciler.probeHealth` 按 `healthcheck.httpGet` + 启用 http 端口探活，间隔 `intervalSec ?? 10`，CLI 每 5s 检查并在变化时经 `reportCurrentState` 回报）；状态新增 `unhealthy`，Hub `applyReportedState` 映射入库并在进入/恢复时追加 `health_check_failed` / `health_recovered` 事件；Service 新增 `POST .../stop`（`desiredState=stopped`，Agent 停容器并保留容器与卷）、`POST .../restart`（`restartRequested` 一次性重启，未运行则启动）、`DELETE ...`（软删 `deletedAt` + `status=stopped`，期望态剔除 → Agent 孤儿回收容器，Volume 保留；同名再声明可复活）；`healthcheck` 采用 Agent 本地探活而非 Docker `HEALTHCHECK`；9 files / 142 tests + typecheck/lint/validate 门禁通过；真实 NAS 冒烟见 D3（健康 `unhealthy`↔`running` 与 stop/restart/delete/事件计数均实测通过） | ① 声明 `healthcheck` 转为 Docker `HEALTHCHECK` 或 Agent 本地探活，状态回传 `unhealthy` 并记事件；② 实现 Service `stop` / `restart` / `delete` API 与 desired 对账联动（delete 保留 Volume/进回收目录）；③ 单测 + 真实 NAS 冒烟；④ 同步 `01/05/09` 状态 | 1b 联调前（M1） | done |
| D3 | 真实 NAS 冒烟 | 2026-12-19 真实 NAS（NAS-01）全链路已跑通（adep `bd8ef8e0` 部署、`98281e9b` 修复并已部署；Agent 镜像 `adep-agent:local` 重建含 A–R+D1/D2/D3）：加入→在线（`nas-agent-01`，上报宿主 IPv6 `2001:db8:...3dc2`）→Hub 构建 API 经 Agent 构建流产出镜像（sha256:5954e21d…）→Service 部署容器 `adep-smoke` 运行、注入 `ADEP_GATEWAY_SECRET`→Volume `/vol1/adep/volumes/smoke-data`→`[::]:18080` 发布、`/ports` directUrls 正确→日志流 44 条→健康切换 `unhealthy`（`health_check_failed`）/恢复 `running`（`health_recovered`）→stop/restart/delete（容器保留/重启/孤儿回收，Volume 保留）→卷删除移入 `/vol1/adep/trash/smoke-data-20261218T203802Z`（row status=trash），events 计数核对一致。**部署发现并修复**：根 Dockerfile deps 清单缺 `packages/agent/package.json`（`bd8ef8e0`）；Agent 容器 bridge 网络看不到宿主 IPv6（改挂 `/proc/1/net/{ipv6_route,if_inet6}` + `ADEP_HOST_PROC_NET`，`host.ts` 解析 `if_inet6`）；Docker stop 客户端 2s 超时短于 `stop?t=10`（适配器 15s/按请求覆盖）；compose secrets 需 `chown 10001:10001`；Hub 生产 `CLUSTER_SIZE=2` 导致 desired/构建派发落到不同 worker（按 06 设 `CLUSTER_SIZE=1`，已留备份）；socket-proxy HAProxy 不能透传 `/grpc`，Agent 容器内构建改用 classic builder（`ADEP_BUILD_ENGINE=classic`，Docker API `/build`；buildx 已在 NAS 主机 D9 实测通过）。**2026-12-19 决策与收口（用户授权按推荐方案）**：Phase 1 保留 **classic builder**，不将 `docker.sock` 挂入 Agent（保持 socket-proxy 安全边界）；buildx 已在 NAS 主机 D9 实测，Agent 容器内 buildx 与支持 HTTP/2 gRPC 的代理留 Phase 2 评估。旧 `p1-d3-smoke` 测试项目及离线节点已删除，旧 Agent 状态备份 `state.smoke-bak-20261219-050602.json` 已清理；TSB 随后经 Hub build API 构建 r3/r4（`libtorrent==2.1.3`）并部署、重启恢复与分享页冒烟通过。外部 IPv6 入站复测归 D10（当前 Mac/Hub 无可用公网 IPv6 源地址，未完成）。 | 重建 `adep-agent:local`（含 A–R）；在 NAS 上：加入→在线→部署容器→Volume `/vol1/adep/volumes/...`→IPv6 端口发布→日志拉取→构建→卷删除进回收目录 全链路通过；证据写入 12 与本表 | 1b 联调前（M1） | done |
| D9 | NAS 构建依赖源实测 | 2026-12-19 NAS（NAS-01，Docker 28.5.2 / buildx 0.29.1）实测完成：本地已有 `python:3.11-slim-bookworm`、`oven/bun:1.3.14-alpine`；`apt-get update` + 安装 `jq` 3s（deb.debian.org 200/0.42s，aliyun-debian 0.19s）；PyPI 首页可达（0.4s）但 `files.pythonhosted.org` 下载 `libtorrent` 轮子 49s 超时无产物；清华/阿里云镜像 2–3s 下载 `libtorrent-2.1.3-cp311-cp311-manylinux_2_17_x86_64.whl`（8.0 MB），`pip install libtorrent==2.1.3 fastapi uvicorn` 4s 且 `lt.session()` 成功；`npm view vue` npmjs 1.56s / npmmirror 0.27s 均返回 3.5.48；临时两阶段 Dockerfile（svc = python:3.11-slim-bookworm + apt + 清华 pip；fe = oven/bun:1.3.14-alpine + `bun install vue`）buildx 构建成功共 16s，镜像与临时目录已清理。结论：Service 基础镜像用 `python:3.11-slim-bookworm`，pip 固定清华源（阿里云备用），npm 用 npmmirror，前端 builder 用本地已有的 `oven/bun:1.3.14-alpine`；已回写 02/06 | 在 NAS 实测 apt/pip/npm 国内镜像可达与 libtorrent 可用；据此定 Service Dockerfile 基础镜像；失败则切「预构建基础镜像（Mac/CI 构建后 docker load 到 NAS）」兜底并回写 02/06 | M1 构建前 | done |

## 二、P1：1c 完成前必须清零

| ID | 债项 | 现状 | 验收标准 | 到期点 | 状态 |
| --- | --- | --- | --- | --- | --- |
| D4 | 构建与全量门禁 | `pnpm run build` 的 nitro 复制静态资源因沙箱文件系统错误未完成；全量 `pnpm run test` 与覆盖率阈值未重跑；`repo.test.ts` 既有 `wechat-app-rewards` 1 例失败 | 在可复现环境跑通 `build` 并说明沙箱差异；全量 test 通过；覆盖率达标；既有失败定性（非本改动）并登记 | 1c 前 | open |
| D5 | PG 契约 | 无 PG 实例，PG 契约未跑；双方言迁移数量一致 | 按 ADR-0038 PG 线冻结：Phase 1 以 SQLite 为验收数据库；PG 契约标 `exempt` 并在 04 注明，解冻另立单 | 1c 前（记录豁免） | exempt |
| D6 | 多路复用流控/背压 | 单元 J 明确无 credit 窗口，write 直接发送依赖 WSS 缓冲 | Phase 1 至少验证大流不阻塞控制心跳；若不实现流控，在 09/13 记录为已知限制 | 1c 前 | open |
| D10 | IPv6 动态地址长期验证 | 路由器 `tsb_nas6` 只做临时/脚本验证，未整机重启/真实前缀切换；NAS `/proc/net/ipv6_route` 未实测。2026-12-19 复测：Mac 无公网 IPv6 源地址（仅 Tailscale ULA/link-local），Hub 无 IPv6 出网，Mac/Hub `curl -6` 到 `[2001:db8:...:3dc2]:18080` 均不可达；NAS 本机访问自身全局地址与 `[::1]:18080` 均 200，NAS/Hub 到路由器 SSH 需密码未改防火墙 | 一次真实前缀变化或路由器重启后：Agent 上报新地址、`ipv6_changed` 事件、Hub direct base 更新、旧 direct_url 失效且分享页给出新地址；**外部 IPv6 客户端入站直连验证需在具备公网 IPv6 的网络（如手机流量/家宽外部）补测** | 1c 前 | open |
| D11 | 控制台/CLI 最小面 | 控制台无「工作节点/服务/存储卷/构建」页面；CLI 无 `adep services ...` 命令 | Phase 1 至少提供 `adep services deploy/logs` 最小 CLI 或等价脚本；控制台面板可后置但需在 07 标明 | 1c 前（最小 CLI） | open |
| D12 | M1 真实种子端到端 | 2026-12-19 M1 最小（S4/S5/最小页面）已落地并部署 `r4`；单测 52 passed；真实容器验证 `engine_ready=true`（libtorrent 会话）、无元数据磁力任务创建/暂停/恢复/重校验/限速/删除、分享创建与公开页/直连 URL、重启后任务恢复（链回 `fetching_metadata`）；但尚未用真实小种子完成 peer 互传下载→自动做种，也未从公网 IPv6 客户端对分享文件执行 `curl -r` 206 下载/流量统计（只在 NAS 本机 `[::1]:18080` 与单测验证 Range/路径安全） | 小体量种子经 tracker/DHT 下载完成进入做种；重启 Service/Agent 后任务与做种数据恢复；经分享页用公网 IPv6 直连 `curl -r` 得到 206 且流量/次数统计增长；失败/边界记录 | M1/1c 前 | open |
| D13 | S2/S3 周期同步与 TorrentShopNX 客户端实测 | 2026-12-19 M2 已落地并部署 `r6`：真实 Gitea `zh_hans` 7,387 条同步/聚合/发布、公网 GET 19,518,624 B 46.14s SHA-256 一致、ETag 304/HEAD/HEAD 200、令牌轮换/开关/错误 404、路径穿越 404、多源故意错误源隔离、跨重启持久化、访问日志令牌脱敏均通过；单测 62 passed（证据见 12「M2」）。**未验证**：12h 定时同步周期未实际等待一轮（仅手动同步/304 与启动调度路径）；真实 TorrentShopNX 客户端（Switch/PC）填 URL 拉取并应用增量未跑（仅按客户端源码口径 HTTP 验证）；多语言（非 `zh_hans`）发布与真机第二有效源合并没有展开（单测覆盖）；目录/上游/发布管理 UI 属 S6 | 真实客户端填 `https://box.adep.top/catalog/zh_hans/ZH_Hans_catalog.json` 拉取并触发增量更新（首次约 46s、第二次 304）；等待至少一次周期同步或模拟到期触发自动同步；多语言发布按配置可用；证据写回 12/13 | 1c 前 | open |

## 三、明确豁免 / 后置

| ID | 项 | 结论 | 依据 |
| --- | --- | --- | --- |
| E1 | BT TCP 16881 中转 | 实验项，默认关闭；移出 1c 验收；Phase 2 先补 peer 发现机制再评估 | 2026-12-19 决策（见 10 §九） |
| E2 | per-Service gateway secret 生成与轮换 | Phase 2；Phase 1a 用共享密钥 | 同上 |
| E3 | 多节点调度、UDP 中转、通用 L4 端口池、计费、Service Bridge、gVisor/Kata | Phase 2/3 | 01/09 既有边界 |
| E4 | 导入已有数据做种、分享密码/限次/并发增强 | Phase 1 后段/Phase 2（按 01 功能清单） | 01 |

## 四、维护规则

1. 每个 1a/1b 单元完成时，同时更新：`07-roadmap.md` 状态表、`12-implementation-progress.md` 证据、本表对应债项。
2. 标 `done` 必须附可复现命令或真机证据摘要（不能只写「已测试」）。
3. 新增未验证项立即在本表登记，禁止只在路线图 `[x]` 里写「未验证」。
4. `1c` 验收前逐项核对 P1 表；`exempt` 必须写明 ADR 或决策依据。
