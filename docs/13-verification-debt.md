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
| D3 | 真实 NAS 冒烟 | 2026-12-19 真实 NAS（NAS-01）全链路已跑通（adep `bd8ef8e0` 部署、`98281e9b` 修复并已部署；Agent 镜像 `adep-agent:local` 重建含 A–R+D1/D2/D3）：加入→在线（`nas-agent-01`，上报宿主 IPv6 `2001:db8:...3dc2`）→Hub 构建 API 经 Agent 构建流产出镜像（sha256:5954e21d…）→Service 部署容器 `adep-smoke` 运行、注入 `ADEP_GATEWAY_SECRET`→Volume `/vol1/adep/volumes/smoke-data`→`[::]:18080` 发布、`/ports` directUrls 正确→日志流 44 条→健康切换 `unhealthy`（`health_check_failed`）/恢复 `running`（`health_recovered`）→stop/restart/delete（容器保留/重启/孤儿回收，Volume 保留）→卷删除移入 `/vol1/adep/trash/smoke-data-20261218T203802Z`（row status=trash），events 计数核对一致。**部署发现并修复**：根 Dockerfile deps 清单缺 `packages/agent/package.json`（`bd8ef8e0`）；Agent 容器 bridge 网络看不到宿主 IPv6（改挂 `/proc/1/net/{ipv6_route,if_inet6}` + `ADEP_HOST_PROC_NET`，`host.ts` 解析 `if_inet6`）；Docker stop 客户端 2s 超时短于 `stop?t=10`（适配器 15s/按请求覆盖）；compose secrets 需 `chown 10001:10001`；Hub 生产 `CLUSTER_SIZE=2` 导致 desired/构建派发落到不同 worker（按 06 设 `CLUSTER_SIZE=1`，已留备份）；socket-proxy HAProxy 不能透传 `/grpc`，Agent 容器内构建改用 classic builder（`ADEP_BUILD_ENGINE=classic`，Docker API `/build`；buildx 已在 NAS 主机 D9 实测通过）。**2026-12-19 S1 联调追加**：TSB 项目 `torrentseedbox` 经 Hub build API 构建 `adep/torrentseedbox:r2`（NAS classic builder）并声明部署 `torrentseedbox` Service → `running`，容器 uid 10001、Volume `/vol1/adep/volumes/torrentseedbox-data`、`*:18080` 监听、`/ports` 返回 IPv6 directUrls，经 `box.adep.top` 网关与直连验证通过（首个 r1 镜像因构建上下文 0700 权限导致非 root 无法读 `/app/app`，Dockerfile 增加 `chmod -R a+rX /app/app` 修复；见 12）。**剩余/待决策**：Agent 容器内 buildx 需 HTTP/2 gRPC 代理或直挂 docker.sock（安全边界取舍），当前 classic builder 已可完整构建 TSB 所需镜像；外部 IPv6 入站仅验证到宿主监听与 directUrl（2026-12-19 Mac/Hub `curl -6` 仍未连通，未用外部探测复测） | 重建 `adep-agent:local`（含 A–R）；在 NAS 上：加入→在线→部署容器→Volume `/vol1/adep/volumes/...`→IPv6 端口发布→日志拉取→buildx 构建→卷删除进回收目录 全链路通过；证据写入 12 与本表 | 1b 联调前（M1） | in_progress |
| D9 | NAS 构建依赖源实测 | 2026-12-19 NAS（NAS-01，Docker 28.5.2 / buildx 0.29.1）实测完成：本地已有 `python:3.11-slim-bookworm`、`oven/bun:1.3.14-alpine`；`apt-get update` + 安装 `jq` 3s（deb.debian.org 200/0.42s，aliyun-debian 0.19s）；PyPI 首页可达（0.4s）但 `files.pythonhosted.org` 下载 `libtorrent` 轮子 49s 超时无产物；清华/阿里云镜像 2–3s 下载 `libtorrent-2.1.3-cp311-cp311-manylinux_2_17_x86_64.whl`（8.0 MB），`pip install libtorrent==2.1.3 fastapi uvicorn` 4s 且 `lt.session()` 成功；`npm view vue` npmjs 1.56s / npmmirror 0.27s 均返回 3.5.48；临时两阶段 Dockerfile（svc = python:3.11-slim-bookworm + apt + 清华 pip；fe = oven/bun:1.3.14-alpine + `bun install vue`）buildx 构建成功共 16s，镜像与临时目录已清理。结论：Service 基础镜像用 `python:3.11-slim-bookworm`，pip 固定清华源（阿里云备用），npm 用 npmmirror，前端 builder 用本地已有的 `oven/bun:1.3.14-alpine`；已回写 02/06 | 在 NAS 实测 apt/pip/npm 国内镜像可达与 libtorrent 可用；据此定 Service Dockerfile 基础镜像；失败则切「预构建基础镜像（Mac/CI 构建后 docker load 到 NAS）」兜底并回写 02/06 | M1 构建前 | done |

## 二、P1：1c 完成前必须清零

| ID | 债项 | 现状 | 验收标准 | 到期点 | 状态 |
| --- | --- | --- | --- | --- | --- |
| D4 | 构建与全量门禁 | `pnpm run build` 的 nitro 复制静态资源因沙箱文件系统错误未完成；全量 `pnpm run test` 与覆盖率阈值未重跑；`repo.test.ts` 既有 `wechat-app-rewards` 1 例失败 | 在可复现环境跑通 `build` 并说明沙箱差异；全量 test 通过；覆盖率达标；既有失败定性（非本改动）并登记 | 1c 前 | open |
| D5 | PG 契约 | 无 PG 实例，PG 契约未跑；双方言迁移数量一致 | 按 ADR-0038 PG 线冻结：Phase 1 以 SQLite 为验收数据库；PG 契约标 `exempt` 并在 04 注明，解冻另立单 | 1c 前（记录豁免） | exempt |
| D6 | 多路复用流控/背压 | 单元 J 明确无 credit 窗口，write 直接发送依赖 WSS 缓冲 | Phase 1 至少验证大流不阻塞控制心跳；若不实现流控，在 09/13 记录为已知限制 | 1c 前 | open |
| D10 | IPv6 动态地址长期验证 | 路由器 `tsb_nas6` 只做临时/脚本验证，未整机重启/真实前缀切换；NAS `/proc/net/ipv6_route` 未实测 | 一次真实前缀变化或路由器重启后：Agent 上报新地址、`ipv6_changed` 事件、Hub direct base 更新、旧 direct_url 失效且分享页给出新地址 | 1c 前 | open |
| D11 | 控制台/CLI 最小面 | 控制台无「工作节点/服务/存储卷/构建」页面；CLI 无 `adep services ...` 命令 | Phase 1 至少提供 `adep services deploy/logs` 最小 CLI 或等价脚本；控制台面板可后置但需在 07 标明 | 1c 前（最小 CLI） | open |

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
