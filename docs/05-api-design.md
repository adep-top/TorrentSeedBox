# 05 接口设计（v2）

分三层接口：

1. **Hub 管理 API**：节点、Service、构建、Volume、端口/路由等平台操作（adep 现有鉴权：登录/OIDC + 管理员白名单）。
2. **Agent 隧道协议**：Agent 主动出站 WSS，内部用多路复用流承载控制 RPC、HTTP、BT TCP、构建、日志。
3. **TorrentSeedBox Service API**：业务 REST / WebSocket / 公开分享 / 目录源接口，经 Hub 网关访问；管理 API 校验 Hub 网关签名头。

## 一、Hub 管理 API

约定：遵循 adep 现有 API 前缀与错误格式（`{ "error": { "code": "...", "message": "..." } }`）；所有接口要求平台登录会话；管理员白名单之外返回 403。

> **实现状态口径（2026-12-19 审查）**：`✅ 已实现` 指 1a（A–R）代码已落地（真实环境验证债见 `docs/13-verification-debt.md`）；`❌ 计划` 指设计已定但代码未实现，不得当作可用接口。表内路径以实际路由为准（`/api` 前缀 + 表内路径）。

### 节点

| 方法 | 路径（示例，落地按 adep 现有项目路由规范） | 状态 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/v1/projects/:projectId/nodes` | ✅ | 节点列表：状态、标签、资源、IPv6 地址、最近心跳 |
| POST | `/api/v1/projects/:projectId/nodes/join-tokens` | ✅ | 创建一次性加入令牌（明文仅返回一次，有效期可配如 30 分钟） |
| GET | `/api/v1/projects/:projectId/nodes/:nodeId` | ❌ 计划 | 节点详情与端口探测结果 |
| PATCH | `/api/v1/projects/:projectId/nodes/:nodeId` | ❌ 计划 | 改显示名/标签；Phase 2 支持 cordon/drain |
| DELETE | `/api/v1/projects/:projectId/nodes/:nodeId` | ❌ 计划 | 移除节点（要求无托管 Service 或先删除） |
| POST | `/api/v1/projects/:projectId/nodes/:nodeId/rotate-key` | ❌ 计划 | 轮换节点密钥 |

- Agent 侧已实现：`POST /api/v1/agent/register`（一次性加入令牌换长期节点密钥，明文只返回一次）、`POST /api/v1/agent/heartbeat`（心跳 + 资源/IPv6 周期上报）；隧道端点见第二节。

Agent 加入命令示例（在 NAS 上执行，令牌经环境变量/文件传入，不写进 shell 历史）：

```text
docker compose run --rm adep-agent join --hub https://adep.<域名> --token-file /run/secrets/join_token
```

### Service 与发布

| 方法 | 路径 | 状态 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/v1/projects/:projectId/services` | ✅ | Service 列表 |
| GET / PUT | `/api/v1/projects/:projectId/services/:name` | ✅ | 读取/声明 Service（端口、卷、placement、资源、健康检查、重启策略、`secretRefs`） |
| GET | `/api/v1/projects/:projectId/services/:name/instances` | ✅ | 实例状态（对账状态、容器、镜像、观测时间） |
| POST | `/api/v1/projects/:projectId/services/:name/deploy` | ✅ | 发布指定 release：下发 reconcile |
| POST | `/api/v1/projects/:projectId/services/:name/rollback` | ✅ | 回滚到上一 release |
| GET | `/api/v1/projects/:projectId/services/:name/releases` | ✅ | release 列表 |
| GET | `/api/v1/projects/:projectId/services/:name/logs?tail=200` | ✅ | 经隧道 `logs` 流拉取日志尾部 |
| GET | `/api/v1/projects/:projectId/services/:name/ports` | ✅ | 端口与公网入口（见下） |
| POST | `/api/v1/projects/:projectId/services/:name/stop` | ✅ | 停止容器并保留容器与 Volume：`desiredRevision+1`、`status=stopped`，期望态 `desiredState='stopped'`，Agent 停容器；未部署 409 `SERVICES_NOT_DEPLOYED`，已 `stopped` 幂等 |
| POST | `/api/v1/projects/:projectId/services/:name/restart` | ✅ | 重启容器：`desiredRevision+1`、`status=deploying`，期望态 `restartRequested=true`，Agent 对运行中未漂移容器执行一次性 `restart`（未运行则启动）；未部署 409 `SERVICES_NOT_DEPLOYED` |
| DELETE | `/api/v1/projects/:projectId/services/:name` | ✅ | 删除 Service（软删 `deletedAt` + `status=stopped`）：期望态剔除该 Service → Agent 孤儿回收容器，Volume 保留；同名重新声明可复活 |
| PATCH | `/api/v1/projects/:projectId/services/:name/ports/:name` | ❌ 计划 | 开关 IPv6 直连、设置展示端口 |
| GET | `/api/v1/projects/:projectId/services/:name/status` | ❌ 计划 | 聚合实例/健康/隧道状态（当前用 `/instances` + 列表） |

> 健康检查（清债 D2，adep `4d59ef9e`）：`healthcheck.httpGet` 由 Agent 本地 HTTP 探活执行（`GET http://adep-<service>:<port><path>`，2xx/3xx 视为健康，间隔 `intervalSec ?? 10`，不转 Docker `HEALTHCHECK`）；探活失败状态回传 `unhealthy`（`services.status` 与 `service_instances.status` 取值均含 `unhealthy`），进入/恢复分别记 `health_check_failed` / `health_recovered` 事件；`probeHealth` 结果不写 `service_ports.probe_status/probe_at`（仍未实现）。`stop`/`restart`/`delete` 事件为 `stop_requested` / `restart_requested` / `delete_requested`。

构建接口实际挂在项目级（不按 Service 分组；与 Service 的关联由 `image_ref`/调用方维护）：

| 方法 | 路径 | 状态 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/v1/projects/:projectId/builds` | ✅ | 创建 `build_jobs`（镜像引用、dockerfile、平台、target、noCache、buildArgs、labels；源码归档 tar 落 Hub 数据目录） |
| GET | `/api/v1/projects/:projectId/builds` | ✅ | 构建列表 |
| GET | `/api/v1/projects/:projectId/builds/:buildId` | ✅ | 构建状态 |
| POST | `/api/v1/projects/:projectId/builds/:buildId/cancel` | ✅ | 取消构建 |
| GET | `/api/v1/projects/:projectId/builds/:buildId/logs` | ✅ | 构建日志（`build_logs` 增量拉取） |

> 原设计中的 `POST .../services/:name/build`、`.../builds/:jobId`、`deploy` 成功后自动发布、`platforms[]`、`timeout_sec` 未按原样实现：以实际 `/builds` 路由与 `build_jobs` 字段为准，`image_ref` 由调用方在创建构建时指定；"构建成功自动部署"由 `adep services deploy <name> --image <imageRef> --wait` 串起（CLI 见 D11/12；构建本身仍需先经 `POST /builds` 上传源码 tar 并等待成功），控制台面板后置 Phase 2。

### Volume 与端口

| 方法 | 路径 | 状态 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/v1/projects/:projectId/volumes?service=&status=` | ✅ | 项目卷列表（用量、状态；可筛选 service/status） |
| GET | `/api/v1/projects/:projectId/volumes/:volumeId` | ✅ | 卷详情（用量、状态、节点） |
| GET | `/api/v1/projects/:projectId/services/:name/volumes` | ✅ | 指定 Service 的卷列表 |
| DELETE | `/api/v1/projects/:projectId/services/:name/volumes/:volumeName` | ✅ | 删除到回收目录（需 owner/admin；经隧道 `volumes` 流调用 Agent 移入回收目录，状态置 `trash`） |
| POST | `/api/v1/projects/:projectId/volumes/:volumeId/resize` | ❌ Phase 2 | Phase 1 卷随 Service 声明与部署自动创建，仅记录用量 |
| GET | `/api/v1/projects/:projectId/services/:name/ports` | ✅ | 端口与公网入口（已登录项目成员）：`{service, serviceId, status, currentRevision, nodeId, ipv6, items:[{name, containerPort, protocol, exposure, publicPort, hostPort, enabled, directUrls}]}`；启用 `ipv6_direct` 的端口 `hostPort=publicPort ?? containerPort`、`directUrls` 为节点上报全局 IPv6 的 `${scheme}://[v6]:hostPort`；未部署 409 `SERVICES_NOT_DEPLOYED`；仅做地址发现，大文件不经 Hub 代理 |
| GET | `/api/v1/projects/:projectId/relay/stats` | ❌ 实验项（未实现） | BT TCP 中转统计；中转为默认关闭的实验项（16881），不属 Phase 1 验收 |

### 网关路由（Hub 边缘）

- `https://adep.<域名>` → adep 控制台。
- `https://box.<域名>` → TorrentSeedBox Service（精确匹配 `box.<PLATFORM_DOMAIN|APP_DOMAIN>`；Phase 1a 由 `BOX_GATEWAY_SERVICE=<projectRef>/<serviceName>` 绑定单个 Service，缺省返回 404 `BOX_GATEWAY_NOT_CONFIGURED`，配置非法 503 `BOX_GATEWAY_MISCONFIGURED`，`BOX_GATEWAY_SECRET` 缺失 503 `BOX_GATEWAY_SECRET_MISSING`）。
- **直连源站引流门页（2026-12-28）**：不带 Cloudflare 壳标记 `x-tsb-shell: 1` 的 HTML 页面导航（GET/HEAD、`Accept` 含 `text/html`，排除 `/api/*`、`/assets/*`、`/healthz` 与 WS 升级）由 Hub 网关直接回 `200 text/html` 单文件引流页（`cache-control: no-store`，不鉴权、不开隧道）：引导微信关注服务号「云柯驿」→ 发送关键字 `tsb` → 自动回复最新地址；二维码由页面同源请求 `GET /api/wechat-funnel` 获取（不可达时仅文字引导），不依赖 Service 存活；页脚展示项目开源仓库地址 `https://github.com/adep-top/TorrentSeedBox`。经 Cloudflare 壳 `tsb-box.842269153.workers.dev` 的请求由壳注入 `x-tsb-shell: 1`，网关据此照常透传（`/games` 等内容与服务不变）。该标记为软门（客户端可伪造，非安全边界），鉴权仍由 Hub 会话与 `X-Adep-*` 签名负责。实现：adep `server/domains/gateway/tsb-funnel.ts` + `server/wiring/box-gateway.ts`；壳：`deploy/cloudflare/src/worker.js`。
- **壳域登录回跳与会话（2026-12-28）**：Worker 壳转发时额外覆盖注入 `x-tsb-shell-origin: <浏览器 origin>`；adep 网关仅在 `x-tsb-shell: 1` 且来源归一化后精确命中 `BOX_GATEWAY_SHELL_ORIGINS`（生产 `https://tsb-box.842269153.workers.dev`）时启用壳域链路，否则未登录 HTML 导航仍按 `Host` 回源站 `box.adep.top`（旧行为）。命中时：未登录 302 到 `<Hub>/login?callbackURL=<Hub 同源引导端点 /api/v1/auth/box-session/bootstrap?returnTo=<壳域当前 path+query>>`；Hub 登录后引导端点校验 returnTo 精确同源、取 better-auth 真实会话 Cookie 原值签 60s 一次性 HMAC 票据（`purpose=box-shell`，绑定 origin/sub/session token/Cookie 原值），302 到 `<壳域>/__adep/box-session?ticket=…&returnTo=…`；网关在引流门页判定**之前**短路该路径（非壳来源/未配置/缺 auth 或票据存储 → 404 `BOX_SHELL_SESSION_UNAVAILABLE`；仅 GET，否则 405），验签并一次性消费票据、比对来源、`findSession` 复核 Hub 会话仍存活，再将 Hub 会话 Cookie 以 **host-only（无 `Domain`）** `Set-Cookie: <name>=<value>; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=min(剩余,12h)` 种到壳域并 302 回 returnTo（Location 不带票据）；失败路径不种 Cookie（跨站 returnTo 回落壳域 `/games`）。之后壳原样转发 Cookie，网关 `resolveSession` 直接解析出身份并注入 `X-Adep-*`，`/api/me` 等正常。票据记账在多实例×进程内实现时启动 fail loud（同 DOM-030）。实现：adep `server/utils/box-shell/*`、`server/domains/auth/box-session/routes.ts`、`server/domains/gateway/box-shell.ts`、`server/wiring/box-gateway.ts`、`server/config-sections/gateway.ts`；Worker：`deploy/cloudflare/src/worker.js`；TSb 前端：`service/web/src/auth.js`、`service/web/src/App.vue`（网关模式登录直接访问受保护路径；异域壳登出改跳当前源站受保护路径重新引导）。
- 网关中间件顺序：剥离客户端 `X-Adep-*` 头、逐跳头与 `Host` → 判断路由是否需要登录（`/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz` 免登录，且只剥离不注入任何身份签名头（直连基地址头除外，见下）；**`/assets/*` 供匿名分享页加载 SPA 静态资源，必须放行且不返回 401/登录跳转**（清债 D1b）；**访客只读游戏目录（2026-12-19 新增）：SPA 入口 `/`、`/games` 与只读 GET/HEAD 的 `/api/catalog/games`、`/api/catalog/games/{id}`、`/api/catalog/collections`、`/api/media/image` 免登录**；其中三个目录 API 为「可选身份」公开路由——匿名直接放行不注入身份头，带有效 Hub 会话时仍注入签名头，供 Service 返回与登录态一致的任务字段；写操作与其余 `/api/*`（任务、分享、上游源、发布、设置、`/api/me`、WS）仍需要 Hub 登录会话）→ 未登录：`/api/*`、WS 升级、非 GET/HEAD、非 HTML 请求返回 401 `BOX_UNAUTHORIZED` 信封，浏览器 HTML GET/HEAD 302 到 `<AUTH_URL>/login?callbackURL=<编码后的 box 绝对地址>`（`x-forwarded-proto` 或 URL 协议 + `Host`）→ 已登录注入 `X-Adep-User-Id`、`X-Adep-Email`、`X-Adep-Service`、`X-Adep-Ts`、`X-Adep-Signature` → **所有 box 请求（含公开路由）注入 `X-Adep-Direct-Base`（按节点最新 IPv6 动态生成 `http://[IPv6]:18080`）、`X-Adep-Direct-Ts`、`X-Adep-Direct-Signature`；无可用 IPv6 时不下发该头** → 打开隧道 `http` 流转发。
- 目标解析：`projectRef`（项目 ID 或 slug）→ Service 当前部署 Release → 首个启用且 `protocol=http`、`exposure=hub_http` 的端口（缺失 503 `BOX_SERVICE_PORT_NOT_FOUND`）→ 节点优先 running 实例所在在线节点，否则项目在线节点按 nodeId 排序首个（无则 503 `BOX_GATEWAY_NO_NODE`）→ 经隧道 `http` 流（meta `{service, port}`）发往 Agent，Agent 固定连接 `adep-<service>:<port>`（`adep-net` 内，不接受任意主机/端口）。
- `http` 流协议（`@adep/types/agent-http`）：请求 = 单行 JSON `AgentHttpRequestHead {type:'http_request', method, path, headers, upgrade?}` + `\n` + 原始请求体字节；响应 = 单行 JSON `AgentHttpResponseHead {type:'http_response', status, statusText?, headers}` 或 `AgentHttpErrorHead {type:'http_error', code, message}` + `\n` + 原始响应体字节（先头行后流式字节，不落盘不整包缓存）。WS 升级：请求头 `upgrade: true`，上游 101 后同一流内用 `[1B type: 0 文本/1 二进制/2 关闭][4B 大端长度][payload]` 帧双向转发（关闭帧 payload = 2B 大端关闭码 + UTF-8 原因）。
- 流式要求：请求/响应体不缓冲落盘；透传 `Range/If-Range/Content-Range/Content-Length/Content-Disposition/ETag/If-None-Match/Last-Modified` 与多值 `Set-Cookie`；不自动 gzip 目录 JSON；HEAD/1xx/204/304 不返回响应体；支持 WebSocket Upgrade；响应头等待超时（`BOX_GATEWAY_HEAD_TIMEOUT_MS` 默认 30000，超时 504 `BOX_UPSTREAM_TIMEOUT`）与流空闲超时（`BOX_GATEWAY_STREAM_IDLE_TIMEOUT_MS` 默认 300000，`<=0` 禁用；超时关流并终止响应流）独立于普通 API；错误信封统一 `{"error":{"code","message","traceId"}}`（上游不可达/拒绝升级 502 `BOX_UPSTREAM_UNREACHABLE`/`BOX_UPSTREAM_ERROR`，上游提前关闭/头行非法 502 `BOX_UPSTREAM_CLOSED`/`BOX_UPSTREAM_BAD_RESPONSE`）。
- 配置（`.env.example`）：`BOX_GATEWAY_SERVICE`（`<projectRef>/<serviceName>`，可选）、`BOX_GATEWAY_SECRET`（≥16 字符，配置 SERVICE 时必填；与 Service 容器环境变量 `ADEP_GATEWAY_SECRET` 同值）、`BOX_GATEWAY_SECRET_FILE`（可选 secret 文件路径，`BOX_GATEWAY_SECRET` 未设置时读取文件内容；文件不可读/为空 fail loud）、`BOX_GATEWAY_HEAD_TIMEOUT_MS`（默认 30000）、`BOX_GATEWAY_STREAM_IDLE_TIMEOUT_MS`（默认 300000，`<=0` 禁用空闲超时）。

### 签名头规范（Hub → Service）

```text
X-Adep-User-Id: <用户ID>
X-Adep-Email: <邮箱或用户名>
X-Adep-Service: <project>/<service>
X-Adep-Ts: <Unix 秒>
X-Adep-Signature: hex(HMAC-SHA256(gateway_secret, METHOD + "\n" + PATH + "\n" + X-Adep-User-Id + "\n" + X-Adep-Ts))
```

- Service 对 `/api/*` 校验时间窗（默认 ±60s）与 HMAC；任一缺失/无效返回 401。公开路由不注入身份 `X-Adep-*` 头、不校验身份签名。**匿名只读目录白名单**（与网关一致，仅 GET/HEAD）：`/api/catalog/games`、`/api/catalog/games/{数字id}`、`/api/catalog/collections`、`/api/media/image`、`/api/wechat-funnel`（服务号引流：服务端代理 Hub `GET /api/v1/wechat/follow-gate/status` 回 `{ok, keyword:"tsb", serviceName, qrImageUrl, hint}`；Hub 不可达/未配/形状不符回 `ok=false`，前端回落占位二维码；只读无副作用，2026-12-28 新增）；无任何 `X-Adep-*` 头按匿名处理，携带任一头则仍严格验签（篡改/残缺 401）。匿名响应裁剪任务归属字段 `has_task/task_id/task_state`、详情 `task=null`、忽略 `has_task` 筛选；带有效签名时返回完整字段。其余 `/api/*` 仍必须带有效签名。
- 签名口径：`METHOD` 为大写 HTTP 方法；`PATH` 为 origin-form 请求目标 `pathname + search`（含 query）；`X-Adep-Service` 为 `<项目 slug>/<service>`；`X-Adep-Ts` 为 Unix 秒（十进制字符串）。
- **管理员白名单与只读账号（2026-12-21 新增）**：网关模式下，仅白名单邮箱具备管理（写）权限，其余已登录账号只读。白名单默认 `adep@foxmail.com`，可用环境变量 `TSB_ADMIN_EMAILS`（逗号分隔，大小写/空白不敏感）或 `config.toml [auth].admin_emails` 覆盖。判定依据网关注入的 `X-Adep-Email`。写方法（`POST`/`PUT`/`PATCH`/`DELETE`）且身份邮箱不在白名单时，Service 兜底返回 403 `TSB_FORBIDDEN_READONLY`「当前账号为只读，仅管理员可执行写操作」；GET/HEAD 读接口对已登录账号正常返回。`/api/me` 的 `permissions` 暴露 `can_write`（布尔）与 `role`（`admin` / `readonly`）；独立部署（standalone）密码登录身份即管理员，`can_write=true`。前端按 `can_write` 隐藏写入口按钮，后端 403 为硬隔离兜底。
- **权限门禁与错误码口径（2026-12-25 §R 盘点，全量矩阵见 [21-permission-matrix.md](21-permission-matrix.md)）**：身份三档——匿名（无凭据，受保护路由 401，`TSB_AUTH_MISSING`/`TSB_AUTH_BAD_SIGNATURE`/`TSB_AUTH_EXPIRED` 等）、只读（已登录非白名单，读接口放行，写/危险写 403 `TSB_FORBIDDEN_READONLY`）、管理员（白名单放行）。设备级 ACL 写路径放行到路由端，由 `_require_device_perm` 分级：无任何 ACL 条目时只读账号记 `TSB_FORBIDDEN_READONLY`；已配置授权但缺对应动作权限记 403 `TSB_FORBIDDEN_DEVICE`；不可见设备先返回 404 `TSB_DEVICE_NOT_FOUND`（IDOR 防护，不泄露资源是否存在）。危险/删除操作服务端二次确认门禁，缺 `confirmed=true` 一律 400 `TSB_CONFIRM_REQUIRED`。设备主动出站端点（`/api/devices/me/*`、`/api/devices/register`）走独立 `X-Device-Token` 鉴权，不属于用户三身份。
- Phase 1a 共享密钥由部署配置提供：Hub `BOX_GATEWAY_SECRET`（或 `BOX_GATEWAY_SECRET_FILE`）与 Service 容器环境变量 `ADEP_GATEWAY_SECRET` 必须同值（Agent 侧支持 `ADEP_GATEWAY_SECRET` 或 `ADEP_GATEWAY_SECRET_FILE`；Service 声明用 `secretRefs: ["ADEP_GATEWAY_SECRET"]` 引用，不写进 `env`；Agent 仅在 `secretRefs` 含该名时注入，未知 ref 或缺密钥时该 Service 对账失败且不创建容器，文件不可读/为空时 Agent 启动 fail loud）；不写日志、不入库明文、不进前端；Phase 1a 不做按 Service 生成/轮换（Phase 2）。

**直连基地址短签名（公开路由也注入，2026-12-19 新增，清债 D1/D1b）**：

```text
X-Adep-Direct-Base: http://[<节点最新全局IPv6>]:18080
X-Adep-Direct-Ts: <Unix 秒>
X-Adep-Direct-Signature: hex(HMAC-SHA256(gateway_secret, "direct-base\n" + X-Adep-Direct-Base + "\n" + X-Adep-Direct-Ts))
```

- 目的：`direct_url` 与发布状态中的直连目录地址由 Hub 按节点最新 IPv6 动态生成；Service 不持久化 IPv6，也不信任客户端伪造的基地址头。**分享页内下载链接不使用该头（2026-12-19 r20）**：始终用相对路径跟随当前访问地址（域名访问 → IPv4/Hub 转发；IPv6 直连地址访问 → IPv6）。
- Service 校验 `X-Adep-Direct-Ts` 时间窗（±60s，可配 `auth.gateway_max_skew_sec`）与 HMAC；失败或缺失时忽略该头，页面回退为 Hub 相对链接，不报错。
- 网关对 `/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz`、`/assets/*` 同样注入该组头（公开路由只读、不注入身份头）；`direct_url` 由 Hub 在分享 API 响应/页面渲染时动态拼出，不落库。

## 二、Agent 隧道协议（WSS）

端点：`wss://adep.<域名>/api/v1/agent/tunnel`，Agent 主动出站 443，使用节点令牌/密钥在握手阶段鉴权。单连接多路复用多个逻辑流（二进制帧：`OPEN/DATA/END/RST/WINDOW`），每流独立流控，避免大流阻塞控制心跳。

| 流类型 | 方向 | 状态 | 用途 |
| --- | --- | --- | --- |
| `control` | 双向 | ✅ | hello/心跳、reconcile 下发、状态/事件上报（JSON 帧，带 revision） |
| `http` | Hub → Agent | ✅ | 一个 HTTP 请求/响应或 WebSocket 升级，流式转发 |
| `build` | 双向 | ✅ | 构建上下文 tar、构建参数；日志与结果回流 |
| `logs` | Hub → Agent | ✅ | 日志尾部拉取 |
| `volumes` | Hub → Agent | ✅ | 卷用量统计、删除移入回收目录 |
| `tcp` | Hub → Agent | ❌ 实验项（未实现） | BT TCP 中转端口到 Service 6881；仅保留默认关闭的实验开关 |
| `rpc` | 双向 | ❌ 计划 | 重启/探活/停止等临时操作（清债 D2 已改走 Agent 本地探活 + desired 对账，不经 `rpc`） |
| `metrics` | Agent → Hub | ❌ 计划 | CPU/内存/磁盘/IPv6/容器状态采样（IPv6 当前随心跳上报） |
| `udp` | 双向 | ❌ Phase 2 | BT UDP 中转数据报（长度前缀封装，后续评估 QUIC） |

控制帧示例（概念）：

```json
{"type":"hello","nodeId":"nas-01","agentVersion":"0.1.0","labels":["arch=amd64","disk=large","builder=true"],"ipv6":["2001:db8:..."]}
{"type":"reconcile","revision":7,"services":[{"name":"torrentseedbox","image":"adep/torrentseedbox:r7","ports":[{"name":"http","containerPort":8080,"hostPort":18080,"ipv6Direct":true},{"name":"bt","containerPort":6881,"hostPort":6881,"ipv6Direct":true}],"volumes":[{"name":"torrentseedbox","mountPath":"/var/lib/torrentseedbox"}],"envRefs":["ADEP_GATEWAY_SECRET"]}]}
{"type":"state","revision":7,"instances":[{"name":"torrentseedbox","status":"running","containerId":"...","health":"healthy"}]}
```

- 安全：隧道只允许访问调度到该节点的 Service 端口与卷；Hub 校验流目标在允许列表内，不提供任意端口转发/内网穿透；节点令牌作用域仅本节点。
- 断连：Agent 指数退避重连；本地保留 desired/current 状态，重连先上报再对账。

## 三、TorrentSeedBox Service API

> 实现状态（2026-12-19）：S1 + M1 最小切片 + S2 目录上游/聚合 + S3 目录发布 + S6 完整 SPA/设置/WebSocket + S5 增强（访问密码与 Cookie、单分享限速、`/assets/*` HEAD）+ S4 做种并发上限（`bt.max_active_seeds` 强制、自动暂停排队与恢复，r13）+ S4 导入已有数据做种（`POST /api/tasks/import`，默认校验/`seed_mode`，r14）已实现：`/api/me`、`/healthz`、`/` 与 `/games`/`/tasks`/`/shares`/`/sources`/`/publish`/`/settings`（Vue3 SPA index）、`/assets/*`（公开长缓存静态资源，GET/HEAD）、`/api/tasks*`、`/api/shares*`、`/api/catalog/*`、`/api/publish*`、`/api/settings`（可热生效设置）、`/api/audit-logs`（操作审计日志）、`/api/system/stats`、`/api/ws`（网关签名鉴权，1s snapshot）、公开 `/s/{token}`（含密码验证入口）、`/s/{token}/verify`、`/s/{token}/{path}`（GET/HEAD/Range + 密码 Cookie 校验 + 限速）、`/catalog/{lang}/{file}` 与 `/c/{token}/{lang}/{file}`（GET/HEAD/Range 按路径）。未实现/增强：设置中的监听端口热改等（见 07/13）。密码尝试速率限制（5 次/10 分钟窗口锁定，超限 429 `TSB_SHARE_PASSWORD_LOCKED`，成功验证清零）与批量目录扫描导入（`POST /api/tasks/import/batch`）已落地（见 17 A1/A2）。

约定：前缀 `/api`（管理，需 Hub 签名头）、`/s`（公开分享）、`/catalog`（公开目录源，令牌模式 `/c/{token}`）、`/healthz`。错误统一 `{"error":{"code":"...","message":"..."}}`；时间 Unix 秒；速率字节/秒。

### 身份

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/me` | standalone：返回 `{authenticated, auth_mode:"standalone"}` 或登录后的 `{authenticated, auth_mode, name, email, user_id, service, permissions}`；gateway：返回网关注入的用户身份与 `hub_url`（Hub 登录基址，可用于「前往 Hub 登录」），即 `{authenticated, auth_mode:"gateway", user_id, email, service, hub_url, permissions}`，其中 `permissions = {can_write: bool, role: "admin"|"readonly"}` |
| POST | `/api/auth/login` | 仅 standalone：管理员密码登录（PBKDF2 校验），下发 `tsb_session` Cookie；gateway 不存在密码登录 |
| POST | `/api/auth/logout` | 退出登录 / 切换账号（两种模式均可用）：standalone 清除 `tsb_session` Cookie 返回 `{authenticated:false}`；gateway 结束 Hub 会话并返回 `{authenticated:false, auth_mode:"gateway", hub_url, login_url, redirect_url}` |

- **standalone**：前端退出后回到本站 `/login`（切换账号时带 `?switch=1&redirect=<当前页>`，登录后回跳）；`/login` 即密码登录页。
- **gateway**：前端账号菜单提供「账号信息 / 切换账号 / 退出登录」。退出时 `POST /api/auth/logout` 可带 JSON `{redirect:"/站内路径"}`（默认 `/games`，拒绝跨站/协议相对路径），Service 以浏览器带来的 Hub 会话 Cookie（仅筛 `__Secure-adep-auth.*` / `adep-auth.*` / `__Secure-better-auth.*` / `better-auth.*`）服务端调用 Hub `POST <hub>/api/auth/sign-out`（`{callbackURL:"/login", disableRedirect:true}`，`Origin: <hub>`），回传 Hub 的清除 Cookie 响应头，并把 `redirect_url` 定为 Hub 返回的 IdP 登出地址（如有，如 OIDC `end_session`）否则为 `<hub>/login?callbackURL=<TSB_PUBLIC_BASE_URL+redirect>`；前端整页跳转完成登出/切换账号。只读账号亦可自助退出（`POST /api/auth/logout` 不受只读写拦截）。
- **Hub 基址**：`TSB_AUTH_HUB_URL`（或 `[auth].hub_url`）显式配置优先；未配置时按 adep 网关约定由 `TSB_PUBLIC_BASE_URL` 的 `box.<域名>` 推导为 `https://<域名>`。未配置且无法推导时 gateway 退出返回 503 `TSB_AUTH_HUB_NOT_CONFIGURED`；Hub 不可达/非 2xx 返回 502 `TSB_AUTH_HUB_UNAVAILABLE`。
- gateway 模式下 `/login` 页面不再展示密码表单，只提示「前往 Hub 登录」并跳转 Hub 登录页。

### 目录

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/catalog/games` | 查询参数：`q`、`genre`、`lang`、`min_size`、`max_size`、`has_task`、`sort`（`relevance/size_desc/size_asc/updated`）、`page`、`page_size`（默认 24，最大 100）。**访客匿名可读（只读公开）**：忽略 `has_task` 筛选并从条目中移除 `has_task/task_id/task_state`；签名请求返回完整字段 |
| GET | `/api/catalog/games/{id}` | 游戏详情（截图、简介、磁力、关联任务状态）。**访客匿名可读**：`task=null` 且 game/versions/related 不含任务归属字段；签名请求返回完整任务对象 |
| POST | `/api/catalog/sync` | 立即同步全部启用源（单源用 `/api/catalog/sources/{id}/sync`），返回 `{ok, results, aggregate, publish}`；单源同步返回 `{ok, result, source, aggregate, publish}`；`aggregate.changed` 且 `publish.auto_publish` 时自动重建发布文件 |
| GET | `/api/catalog/sources` | 上游源列表：配置、启用、优先级、上次同步、状态、条目数、错误、是否 304 |
| POST | `/api/catalog/sources` | 新增上游源：`{name, type, url, mirrors?, lang, priority?, enabled?, sync_interval_hours?, headers?}` |
| PUT | `/api/catalog/sources/{id}` | 修改上游源（部分字段；修改后立即重聚合，`aggregate.changed` 时自动发布；敏感请求头返回值掩码为 `***`，回传 `***` 保留旧值） |
| DELETE | `/api/catalog/sources/{id}` | 删除上游源并立即重聚合/自动发布（缓存文件清理；已发布墓碑在下一次重建生成）；请求体须 `confirmed=true`，缺/假 400 `TSB_CONFIRM_REQUIRED` |
| POST | `/api/catalog/sources/{id}/test` | 只抓取解析不入库，返回状态码、条目数、耗时、样例 |
| POST | `/api/catalog/sources/{id}/sync` | 单独同步某个源 |

### 目录发布

管理接口（需签名头）：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/publish` | 发布状态与配置：`enabled`、`public_base_url`、`languages`、令牌开关、各语言 `client_url`、条目数、`published_at`、`etag`、`catalog_version`（`public_ipv6_base_url` 已废弃，`direct_url` 由 Hub 按节点最新 IPv6 动态生成） |
| PUT | `/api/publish/settings` | 修改发布配置（`enabled`、`public_base_url`、`languages`、`access_token_enabled`、`auto_publish`） |
| POST | `/api/publish/rebuild` | 立即按当前聚合结果重建发布文件（内容未变不改 ETag） |
| GET | `/api/publish/preview/{lang}` | 返回发布文件前若干条摘要与字段检查结果 |
| POST | `/api/publish/access-token/rotate` | 轮换访问令牌，旧令牌立即失效 |

公开接口（免登录，只读静态快照，兼容 TorrentShopNX）：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET / HEAD | `/catalog/{lang}/{FileName}_catalog.json` | 目录整包，如 `/catalog/zh_hans/ZH_Hans_catalog.json`；支持 `If-None-Match`→304；返回 `ETag`、`Last-Modified`、`Cache-Control: no-cache`、`Content-Type: application/json; charset=utf-8` |
| GET / HEAD | `/catalog/{lang}/catalog_diff.json` | 增量地址；`deleted_topic_ids` + `added_or_updated`（全量回落时含所有已发布语言 key；携带可命中历史版本的 `If-None-Match` 时仅返回相对该版本的变更条目）；同样 ETag/304、gzip |
| GET / HEAD | `/c/{token}/{lang}/...` | 开启令牌前缀后的地址；令牌错误/缺失返回 404 |

- 不返回管理敏感头；支持 `Accept-Encoding: gzip`（静态文件复用同目录 `.gz` 预压缩缓存，动态增量 diff 实时压缩；响应带 `Content-Encoding: gzip` 与 `Vary: Accept-Encoding`，ETag 不因编码变化；`gzip;q=0` 不接受）；`lang` 或文件名不存在返回 404 JSON；文件名仅允许该语言 `{FileName}_catalog.json` 与 `catalog_diff.json`，语言/文件名严格白名单拒绝路径穿越。
- diff 为 `{"version":1,"deleted_topic_ids":[...],"added_or_updated":{"<langKey>":[...]}}`（不含时间戳，内容不变时字节/ETag 稳定；全量回落时 `added_or_updated` 含所有已发布语言 key 的当前全量）。
- 增量 diff：`If-None-Match` 不匹配当前 ETag 但命中保留中的历史版本快照 ETag 时，`added_or_updated` 只返回相对该快照有变化/新增的条目（仅请求语言 key），`deleted_topic_ids` 为该快照中有而当前没有的 topic；响应 ETag 为当前已发布 diff ETag。无/未知/过旧 ETag（或回滚等当前发布与最新快照不一致状态）回落全量 diff。
- 开启 `access_token_enabled` 后 `/catalog/...` 返回 404，仅 `/c/{token}/...` 可访问（关闭时 `/catalog` 公开；令牌错误/缺失/旧令牌返回 404，轮换立即生效）；`publish.enabled=false` 时所有公开目录 404。
- 访问日志对 `/c/{token}`、`/s/{token}` 的令牌段脱敏为 `<redacted>`。
- 经 Hub 访问：`https://box.<域名>/catalog/zh_hans/ZH_Hans_catalog.json`（首次整包约 21.8 MB 约 48 s，之后 ETag/304 流量小）；IPv6 直连目录地址由 Hub 用 `X-Adep-Direct-Base` 拼出（如 `http://[IPv6]:18080/catalog/...`，不占阿里云带宽），Service 不持久化该地址。

### 任务

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/tasks` | 任务列表实时快照（状态、进度、速率、已上传、分享率、peers、seeds、大小、保存路径、分享摘要、`auto_paused` 等待做种槽位标记、下载排队任务的 `queue_position`（1 起始，其他状态为 `null`）） |
| POST | `/api/tasks` | `{game_id}` 或 `{magnet, title?}` 创建；重复 infohash 返回已有任务并标记 `duplicate: true`；活跃下载已达 `bt.max_active_downloads` 时不再 409，而是创建并进入下载队列（201，`task.state=queued`、`queue_position` 为排队位次，引擎暂停，槽位释放后按加入顺序自动恢复）；仅磁盘阈值 507 `TSB_LOW_DISK_SPACE` 仍拒绝 |
| GET | `/api/tasks/{id}` | 详情（`task.files` 元数据文件列表：元数据就绪后返回，libtorrent 2.1 索引 API 并过滤 `.pad` 填充文件；S2 起关联 `game_id` 任务） |
| POST | `/api/tasks/{id}/pause` / `resume` / `recheck` | 暂停 / 恢复 / 重新校验；做种上限已满时恢复已完成任务 409 `TSB_MAX_ACTIVE_SEEDS`；下载任务的活跃下载槽位已满时恢复不报错而进入 `queued` 下载队列；暂停 / 删除 / 下载完成 / 修改并发上限都会触发下载与做种槽位重排（自动恢复排队任务） |
| PATCH | `/api/tasks/{id}` | 修改 `download_limit`、`upload_limit`、`seeding`、`title` |
| DELETE | `/api/tasks/{id}?delete_data=false` | 移除任务；`delete_data=true` 同时删数据目录并撤销分享；请求体须 `confirmed=true`，缺/假 400 `TSB_CONFIRM_REQUIRED` |
| POST | `/api/tasks/import` | 导入 `data/` 下已有数据做种（r14 已实现）：`{path, magnet? \| game_id?, title?, seed_mode?}`；`path` 相对数据根且须为 `data/` 下非空目录（越界/空目录/不存在 400 `TSB_IMPORT_PATH_INVALID`）；`magnet` 与 `game_id` 二选一，二者皆缺时要求目录名为 40 位 hex/32 位 base32 infohash 并据此匹配目录库 `games.btih`（未匹配用最小 btih magnet）；默认全量哈希校验本地数据后做种，`seed_mode=true` 跳过校验直接做种；重复 btih 返回已有任务 `duplicate:true`（200）；`notes=import:<path>`（`seed_mode` 追加 ` (seed_mode)`）；受磁盘阈值 507 约束；导入做种任务（`notes=import:*`）不占用下载并发槽位 |
| POST | `/api/tasks/import/batch` | 批量扫描父目录下子目录逐个导入做种（17 A1）：`{parent_path, seed_mode?, recursive?}`；`parent_path` 须为 `data/` 内目录（可为 `data/` 本身，越界 400 `TSB_IMPORT_PATH_INVALID`）；逐项复用单任务 `import_task` 路径；返回 `{parent_path, total, imported, duplicate, skipped, failed, items:[{path, status, btih?, title?, reason?}]}`；空目录/非法名等 400/404 记 `skipped`，其余异常记 `failed`，不中断整批；`recursive=true` 时递归扫描全部子目录，默认仅直接子目录 |

### 分享

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/tasks/{id}/share` | 创建分享：`{expires_in_days?, max_downloads?, password?, download_limit?, max_concurrent?}` → 返回 `page_url`（稳定的 `https://box.<域名>/s/{token}`）、`direct_url`（Hub 按节点最新 IPv6 动态生成的 `http://[IPv6]:18080/s/{token}`，默认主下载路径；节点无 IPv6 时为空）与令牌；`password` 为 1~128 字符可选访问密码（PBKDF2-HMAC-SHA256 加盐存 hash，明文不入库）；`download_limit` 为单分享限速字节/秒（0 跟随 `share.global_download_limit`，两者均非零取较小值）；`max_concurrent` 为单分享下载并发上限（0 跟随全局 `share.max_concurrent_downloads`）；Hub 不代理文件字节，大文件走节点 IPv6 直连 |
| GET | `/api/shares` | 全部分享及下载次数、流量、状态（区分直连流量与 Hub 代理流量）；`direct_url` 按请求时节点最新 IPv6 动态拼出 |
| DELETE | `/api/shares/{id}` | 撤销分享；请求体须 `confirmed=true`，缺/假 400 `TSB_CONFIRM_REQUIRED` |
| — | 公开 `GET /s/{token}` | 分享页/元数据：标题、文件列表与大小、状态；页面内下载链接一律用相对路径跟随当前访问地址（`https://box.<域名>` 访问 → IPv4/Hub 转发；`http://[IPv6]:18080` 访问 → IPv6 直连），不取网关注入的 `X-Adep-Direct-Base`（2026-12-19 r20）；有密码且未验证时仅返回验证入口（不泄露标题/文件列表/链接） |
| — | 公开 `POST /s/{token}/verify` | 已实现：接受 form（`password`）或 JSON `{password}`；错误 401（form 返回带错误提示 HTML，JSON 返回 `TSB_SHARE_PASSWORD_INVALID`）；窗口内失败达阈值（5 次/10 分钟，内存计数）后再尝试返回 429 `TSB_SHARE_PASSWORD_LOCKED`（form 返回锁定提示 HTML）；成功验证后清空该分享失败计数；无密码分享直接 303 回分享页；成功 303 回 `/s/{token}` 并种 `tsb_s_<id>` Cookie（`HttpOnly; SameSite=lax; Path=/s/{token}; Max-Age=604800`，https/`X-Forwarded-Proto: https` 时加 `Secure`；值为 `HMAC(ADEP_GATEWAY_SECRET, "share-auth:v1:"+token+":"+password_hash)`，Cookie 值不含口令）；JSON 请求返回 `{verified:true,password_required:true}` |
| — | 公开 `GET/HEAD /s/{token}/{path}` | 下载：默认在 Service IPv6 直连（宿主 18080）提供 `HEAD`、`Range`（206/416）、`If-Range`；受密码保护且未验证（Cookie 无效/缺失）返回 401 `TSB_SHARE_PASSWORD_REQUIRED`；流式、按单分享/全局限速较小值节流、记录流量；该分享并发下载会话达上限时返回 429 `TSB_SHARE_CONCURRENCY_LIMIT`。Hub 默认不代理文件字节（大文件走节点 IPv6 直连；阿里云出方向仅 ~3.6 Mbps） |

响应头：`Accept-Ranges: bytes`、`Content-Disposition: attachment; filename*=UTF-8''<urlencoded>`、`Content-Length` / `Content-Range`。

- 访问密码：`password`（1~128 字符）以 PBKDF2-HMAC-SHA256（120k 迭代、随机盐）哈希存 `share_links.password_hash`；未验证 `GET /s/{token}` 只返回验证表单，未验证下载/HEAD 返回 401 `TSB_SHARE_PASSWORD_REQUIRED`；Cookie 名 `tsb_s_<sha256(token)[:16]>` 与令牌及当前密码 hash 绑定。密码失败尝试按令牌在内存计数，5 次/10 分钟窗口锁定（429 `TSB_SHARE_PASSWORD_LOCKED`），成功验证清零；计数为内存态，服务重启后复位。
- 单分享限速：`share_links.download_limit`（字节/秒，0 跟随全局）；下载流按 `share.global_download_limit` 与单分享值中非零较小值节流（仅一个非零用该值，两者皆 0 不限）。
- 单分享并发：`share_links.max_concurrent`（0 跟随全局 `share.max_concurrent_downloads`，都为 0 不限）；内存计数，下载会话占用槽位、响应结束释放，超限 429 `TSB_SHARE_CONCURRENCY_LIMIT`；计数为内存态，服务重启后复位（与密码尝试计数同口径）。

- 直连 18080 仅暴露公开路由（`/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz`、`/assets/*` 与公开分享页所需 SPA 入口）及访客只读目录 API（`GET /api/catalog/games`、`GET /api/catalog/games/{id}`、`GET /api/catalog/collections`、`GET /api/media/image`，匿名响应已裁剪任务字段）；其余 `/api/*` 无 Hub 签名一律 401。接受明文 HTTP；节点 IPv6 变化后旧 `direct_url` 失效，以 Hub 动态生成的为准。

### 设备接入与远程下发（B6 阶段 1）

> 设备主动出站注册与拉取任务，独立设备 token（`X-Device-Token`）鉴权，不套用用户会话/网关签名；管理端点沿用现有 admin/只读身份。架构、网络边界与真机验证口径见 `docs/15-switch-remote-control-design.md` §12。阶段 1 仅平台侧骨架（注册/队列/回写/单测），设备端轮询客户端待容器编译 + 真机验证后落地。

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/devices/register` | 设备 | 注册 `{device_id, hostname?, firmware?, capabilities?}`，返回 `{device_id, token, registered}`；token 明文仅首次注册返回一次，库内只存 SHA-256 哈希；已存在则保留原 token，仅刷新展示信息与心跳 |
| GET | `/api/devices/me/tasks` | 设备 | `X-Device-Token` 鉴权，返回本设备 `dispatched` 待办（`action/title_id/title/nsp_url`）；token 无效/缺失 401 `TSB_DEVICE_UNAUTHORIZED` |
| POST | `/api/devices/me/tasks/{id}/report` | 设备 | 回写 `{state, result_code?, result_msg?, detail?}`；`state ∈ dispatched/downloading/installing/done/failed`，终态记 `reported_at`；任务归属校验，跨设备回写 404 |
| GET | `/api/devices` | admin/只读 | 已注册设备列表（hostname/firmware/capabilities/status/心跳） |
| GET | `/api/devices/{device_id}/tasks` | admin/只读 | 设备任务历史（倒序） |
| POST | `/api/devices/{device_id}/dispatch` | admin | 分发 `{action, title_id?, title?, nsp_url?, params?, confirmed?}`；`install` 须 http/https 直链；`reboot/shutdown/app_uninstall/app_exit/fs_delete/fs_move` 须 `confirmed=true`；命中受保护路径（密钥、`remote.conf`、boot、sysmodule 自身）缺确认 400 `TSB_CONFIRM_REQUIRED`；未注册设备 404 `TSB_DEVICE_NOT_FOUND` |
| POST | `/api/devices/{device_id}/tasks/{task_id}/retry` | admin | 管理员手动重试单个失败任务；请求体 `{confirmed: true}`，缺确认 400 `TSB_CONFIRM_REQUIRED`；非失败状态 400 `TSB_INVALID_REQUEST`；达 `max_retries` 上限 400 `TSB_RETRY_LIMIT_REACHED`；确定性失败（票据失效 / nomem / 权限 / 参数等）400 `TSB_TASK_NOT_RETRYABLE`；成功后任务重置为 `dispatched`、`retries+1`，写审计 `device.task_retry` |

任务状态机：`dispatched → downloading → installing → done / failed`。设备端点不计入用户操作审计；设备 token 存 SD 配置文件，不硬编码进设备端。

**合集一键安装（E2，base+patch+DLC；2026-12-23 工作区落地，待部署验收）**：合集复用既有 NSZ 转换 → 票据 → `PUSH`（唯一 `tsb_push_job_<id>.nsp`）→ install → 续传/重试 → 自动清理链路，不改 `on_install_done_action=none`、不自动关机。请求体来源口径同任务创建：`{magnet} | {game_id, variant_id?}`，可选 `title`、`title_id`（16 位十六进制）。

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/devices/{device_id}/bundles` | admin/只读 | `{items:[bundle]}`，倒序上限 100；bundle 含 `id/device_id/name/torrent_task_id/state/summary/error/source_payload/created_at/updated_at/finished_at/items/timeline` |
| POST | `/api/devices/{device_id}/bundles/preview` | admin | **严格只读**：不创建 torrent 任务/合集/计划项，只复用既有任务磁盘文件；无既有任务返回空计划 + 明确 issue；返回 `{name, title_id, plan:{items, issues, summary}, source_file_count}`；解析失败/来源非法 400 `TSB_INVALID_REQUEST` |
| POST | `/api/devices/{device_id}/bundles` | admin | 创建合集；源文件未落盘先 queued，后台下载完成后补解析计划再逐项推进；201 `{bundle}`；写审计 `device.bundle.create` |
| GET | `/api/devices/{device_id}/bundles/{bundle_id}` | admin/只读 | 合集明细 + 本合集过滤后的 `device_events` 时间线（`detail.bundle_id` 或文案 `#<id>` 命中，最多 30 条）；路径 device_id 与合集归属不一致 404 `TSB_BUNDLE_NOT_FOUND` |
| POST | `/api/devices/{device_id}/bundles/{bundle_id}/cancel` | admin | 取消未启动项；在途项保留到回传终态；请求体 `{confirmed: true}`，缺确认 400 `TSB_CONFIRM_REQUIRED`；已取消合集不可重试 409 `TSB_BUNDLE_CANCELED`；跨设备 404 `TSB_BUNDLE_NOT_FOUND`；审计 `device.bundle.cancel` |
| POST | `/api/devices/{device_id}/bundles/{bundle_id}/retry` | admin | 整体重试仅回 failed 项为 planned，已完成项保持 done；`{confirmed: true}`；跨设备 404 `TSB_BUNDLE_NOT_FOUND`；审计 `device.bundle.retry` |
| POST | `/api/devices/{device_id}/bundles/{bundle_id}/items/{item_id}/retry` | admin | 仅重试该 failed 项；`{confirmed: true}`；跨设备 404 `TSB_BUNDLE_NOT_FOUND`；审计 `device.bundle.retry` |
| POST | `/api/devices/{device_id}/bundles/{bundle_id}/items/{item_id}/review` | admin/install | 待复核（`needs_review`）项人工放行：`decision=approve` 解除复核回 `planned` 参与编排；`decision=mark_installed` 人工确认已装同版本置 `skipped`；`{confirmed: true}`，缺确认 400 `TSB_CONFIRM_REQUIRED`；非 `needs_review` 项 400 `TSB_INVALID_REQUEST`；跨设备 404 `TSB_BUNDLE_NOT_FOUND`；审计 `device.bundle.review`。APP LIST 快照回传后可判定的待复核项由后台自动解除（已装跳过 / 否则回 planned），缺 TitleID 条目继续保留复核 |
| GET | `/api/devices/{device_id}/diagnostic-pack` | admin/写权限 | 设备一键诊断包（脱敏 ZIP，`?format=json` 返回 JSON）；汇总状态/APP LIST 快照/任务/事件/告警/审计/`sys25.log` 尾部；`?await_log=true` 时实时抓取放宽到 90s 预算（LS 45s），首轮超时/回包拒绝/设备错误/未上报条目在**总预算内**自动补跑一轮（结果附加 `retried` 布尔、`ls_ms`/`get_ms`/`attempts`/`attempt_count`；离线/不可用不重试）；实时抓取失败回落上次成功缓存（`cached=true`/`stale=true`/`fallback_reason`）并后台预热一次；默认快速导出不阻塞设备异步链路、优先携带后台刷新脱敏缓存；离线/超时/权限失败/文件不存在降级 warning 且不阻塞其他分区；审计 `device.diagnostic_pack` |
| POST | `/api/devices/{device_id}/diagnostic-pack/log-refresh` | admin/写权限 | 后台异步刷新设备 `sys25.log` 脱敏缓存（202；后台守护线程只读 LS→GET，90s 预算 / LS 45s；成功结果脱敏后入进程内缓存；在途 409；只读身份 403；审计 `device.diagnostic_log_refresh`） |
| GET | `/api/devices/{device_id}/diagnostic-pack/log-refresh` | admin/写权限 | 查询后台刷新状态（`idle/pending/success/failed` + 脱敏结果与时间戳/行数/字节/截断/耗时元数据）；只读身份 403 |
| GET | `/api/devices/{device_id}/media-sync` | view（只读可看） | G3 素材同步状态：`state/queued/last_cursor/last_sync_at/pending_count/error/subdir/limit/summary/total_bytes/items/progress`，另透出 `album_root`（探测命中的相册根，空串=未探测）与 `album_roots`（候选根清单）；item 含 `id/source_path/rel_path/file_name/ext/size/sha256/state/error/sync_at/transfer_id`；只读身份可查。`progress` 为 H2 分片进度（供前端消费）：`stage`（`idle/enumerating/dispatching/done/failed/cleared`）、`dirs_enumerated`（已枚举目录数）、`dirs_queued`（游标队列剩余目录数）、`current_subdir`（最近含文件的子目录相对路径）、`files_seen`（已落清单文件数）、`files_pulled`（已归档数）、`bytes_pulled`（已归档字节）、`cursor`（最近完成 epoch 游标）、`started_at`、`elapsed_sec`、`dead_dirs`（死目录计数）、`failed_dirs`（瞬时失败目录计数） |
| POST | `/api/devices/{device_id}/media-sync` | admin/写权限 | 后台异步触发一轮增量素材同步（**202** 受理、后台守护线程驱动、HTTP 不阻塞；在途 409 `TSB_SYNC_ALREADY_RUNNING`；离线 409）；body `{"subdir":"年/月/日(可选)","limit":1–50}`；`subdir` 规范化防穿越、`limit` 夹紧；H2 分层异步枚举：先列顶层年目录再逐月/逐日展开，每目录独立 LS，空目录/死目录缓存跳过；全量模式后台分片推进（单片目录数 `_ENUM_TICK_DIRS` + 墙钟 `_ENUM_TICK_SEC` 双预算），队列/已访问/失败目录与阶段计数持久化在 `walk_cursor`，可中断续跑、进程重启凭游标恢复；单次 LS 35s；只读身份 403；审计 `device.media_sync.run` |
| POST | `/api/devices/{device_id}/media-sync/cleanup` | admin/写权限 | 清理平台归档副本：`confirmed=true` 门禁，否则 400 `TSB_CONFIRM_REQUIRED`；仅删平台归档目录与清单、游标清零（`cleared`），不产生任何设备侧写任务；审计 `device.media_sync.cleanup` |
| GET | `/api/devices/{device_id}/media-sync/items/{item_id}/download` | view（只读可下载） | 下载已归档素材（受控路径二次 containment：拒 `..` 穿越/非法段/符号链接/越界；非 synced 409、缺失 404）；审计 `device.media_sync.download` |
| GET | `/api/media-auto-sync/status` | view（只读可看） | J1 定时相册同步只读状态：配置回显（`enabled/interval_minutes/subdir/limit`）+ 最近一轮 `last_run_at/last_result/last_reason/next_due_at/devices`（分设备 `triggered/skipped/failed` + `reason`）；不触发同步；写操作走既有 `/api/settings` 设置框架 |

> **相册根配置（平台配置，非 Service 写接口）**：候选根清单可经 `config.toml` `[media] album_roots`（字符串列表）或环境变量 `TSB_MEDIA_ALBUM_ROOTS`（逗号分隔）覆盖；默认 `["/Nintendo/Album", "/emuMMC/SD00/Nintendo/Album"]`（`/Nintendo/Album` 为实测有效根、优先，emuMMC 路径为候选）。校验白名单前缀 `/Nintendo/`、`/emuMMC/SD00/`、`/emuMMC/SD01/`；空串/相对路径/`..`/`.` 段/非法字符段/非白名单前缀/类型不符整体回退默认。同步开始按候选顺序只读 `fs_list` 探测，选中第一个存在的根；失效候选记入 `album_unavailable` 且不计入 `progress.dead_dirs`（`dead_dirs` 只统计用户可见真实死子目录）。

计划项（item）字段：`id/bundle_id/position/title_id/file_name/source_file_rel/content_type/version/contents/state/skip_reason/result_code/result_msg/source_sha256/product_sha256/device_download_job_id/device_task_id/created_at/updated_at`。合集状态：`queued → installing → done / failed / canceled`；项状态：`planned / needs_review / skipped / installing / done / failed / canceled / conflict`。排序全局按 `base → patch(版本降序) → DLC → unknown`；重复版本补丁标 `conflict`；缺本体记 issue；设备应用列表从未同步（`needs_review`）不静默跳过，**且不自动建 job 安装**——无其他可执行项时合集 failed 并写明 N 项待人工复核；有快照且已装同版本/更高版本标 `skipped`。单项终态/result_code/result_msg/产物哈希/失败原因独立隔离，失败项之后的项不被污染。ContentMeta 解析顺序：明文 `*.cnmt.xml` → 二进制 CNMT NCA（r90 起按 nsz 5.0.0 口径：NCA3/2 魔数 @0x200、段表 4×0x10 @0x240 ×0x200 media units、内层 PFS0 @sectionStart 0x40；旧 0x100/0x4000 口径已废弃）→ 文件名/后缀兜底；按条目 offset/size 局部 seek，不整文件入内存。迁移 023 新增 `device_install_bundles` / `device_bundle_items` 两张表，并给 `device_download_jobs` 增 `source_file_rel TEXT NOT NULL DEFAULT ''`（合集项绑定具体源文件；空串沿用既有最大文件回退）；历史 job/task 表兼容不变。

**预配设备与状态心跳（B6 阶段 1.5 S1 已实现，设计见 `docs/15` §13）**：

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/devices` | admin | 预配设备 `{name}`，返回 `{device, token, config}`，初始 `link_state=pending` |
| PATCH | `/api/devices/{device_id}` | admin | 改显示名 `{name}` |
| POST | `/api/devices/{device_id}/token/rotate` | admin | 重置 token；请求体须 `{"confirmed": true}`，缺确认 400 `TSB_CONFIRM_REQUIRED`；返回新 `{token, config}`，**新 token 明文仅本次响应返回一次**，库内只存哈希/提示串，旧 token 立即失效；上一版 token 哈希/密文保留到 `prev_*` 列供闭环前回滚（仅最近一版）；响应与审计日志不回显旧/新明文；写审计 `device.token.rotate`。设备侧 v46 起轮询内重读 `remote.conf`，新配置写回 SD 后下一轮免重启热生效（无需重启 sysmodule） |
| POST | `/api/devices/{device_id}/token/rotate/revert` | admin | 回滚到上一版 token（D49 安全网）；请求体须 `{"confirmed": true}`，缺确认 400 `TSB_CONFIRM_REQUIRED`；无保留上一版时 409 `TSB_NO_PREV_TOKEN`；回滚后上一版恢复为当前 token、`prev_*` 清空，被换下的新版立即失效；返回 `{token, config}`，明文仅本次响应；审计 `device.token.revert`，不落明文 |
| GET | `/api/devices/{device_id}/config` | admin | 下载 `remote.conf`（`no-store`，写审计）；自注册设备未保存 token 时 409 `TSB_DEVICE_CONFIG_UNAVAILABLE`，需先重置 Token |
| GET | `/api/devices/{device_id}/bundle` | admin | 下载部署包 ZIP（**包内即为 SD 卡最终目录结构**：`atmosphere/contents/010000000000bda2/exefs.nsp`、`flags/boot2.flag`、`switch/tseed-bridge.nro`、`switch/agent/{awake.flag,remote.conf}`、`安装说明.txt`、`SHA256SUMS.txt`；解压后整目录拖到卡根目录即可；`no-store`，写审计） |
| DELETE | `/api/devices/{device_id}` | admin | 删除/吊销设备，请求体需 `{"confirm": "<device_id>"}` |
| GET | `/api/devices` | admin/只读 | 视图新增 `name/display_name/link_state/machine_state/foreground_title_id/foreground_title/battery/charging/storage_free/uptime_s/state_updated_at/token_hint/source/has_config` |
| GET | `/api/devices/stats` | admin/只读 | 只读运维统计：`devices`（`total/online/offline/online_rate`）、`offline_reasons`（离线原因计数，键如 `heartbeat_timeout`/`unknown`）、`transfers`（`by_state` 各状态次数与字节数、`total`、`avg_duration_sec`、`recent` 最近 20 条）。口径见 `docs/19` §4.3；只读账号可读 |
| GET | `/api/device-assets`、`/api/device-assets/{file}` | admin | 设备端部署文件清单与白名单下载 |
| POST | `/api/devices/me/heartbeat` | 设备 | `X-Device-Token` 鉴权，上报 `{machine_state, foreground_title_id?, battery?, charging?, storage_free?, uptime_s?, firmware?, capabilities?}`，刷新在线状态与机器状态 |

`link_state`（`pending/online/offline`，TTL `max(45s, 3×poll_interval_s)`）与 `machine_state`（`idle/in_game/installing/sleeping/unknown`）分离；详情见 `docs/15` §13.2–13.5。

### 单设备 ACL 与分级权限（E5，2026-12-23；r79 已部署）

> 管理员全权 bypass；普通/只读账号按「身份 + 设备」授权。权限分级：`view`（查看设备/任务/应用/活动/传输）、`transfer`（文件传输下发/取消/暂存）、`install`（安装/磁力/合集安装下发）、`danger`（重启/关机/卸载/退出游戏/文件删除移动/重置 Token/删除设备/清理传输记录）。

- **兼容口径**：某身份在 ACL 表中**没有任何条目**时沿用现状——只读账号可查看现有设备、不可写；一旦为该身份配置任意条目，进入最小权限模式：只可见/可操作被授权的设备，未授权设备在列表、详情、任务、应用、活动、传输等接口一律 404 `TSB_DEVICE_NOT_FOUND`（防跨设备 IDOR）。
- **身份键**：网关模式存归一化邮箱（`actor_kind=email`）；独立部署会话存 subject（`actor_kind=subject`）。ACL 只存标识与权限列表，不存 token/密码/URL 凭据。
- **动作→权限映射**：dispatch 按 action 映射（查询类 view；安装/磁力/合集安装 install；重启/关机/卸载/退出游戏/文件删除移动 danger）；传输创建/取消/清理→transfer；任务/Job 重试、合集创建/取消/重试→install；未命中动作归 danger。Token 重置、设备新增/删除/改名、ACL 管理、配置/部署包下载、平台记录写仍仅 admin，不随 ACL 分级放开。
- **校验顺序**：先校验设备可见性（不可见 404 `TSB_DEVICE_NOT_FOUND`），再校验具体动作权限（缺权 403 `TSB_FORBIDDEN_DEVICE`；身份无任何 ACL 条目时回退只读 403 `TSB_FORBIDDEN_READONLY`）。

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/devices/{device_id}/acl` | admin | 列出该设备的授权条目 `{items:[{id, actor_kind, actor_key, device_id, permissions, created_at, created_by}]}` |
| PUT | `/api/devices/{device_id}/acl` | admin | 新增/覆盖授权；体 `{actor_kind, actor_key, permissions:[view/transfer/install/danger]}`；`permissions` 含非法值 400 `TSB_INVALID_REQUEST`；至少保留 `view`；写审计 `device.acl.update` |
| DELETE | `/api/devices/{device_id}/acl/{entry_id}` | admin | 撤销授权；条目不存在 404 `TSB_ACL_NOT_FOUND`；写审计 `device.acl.revoke` |

`/api/me` 响应 `permissions` 增补：`all_devices`（admin 为 true）、`devices`（按设备映射已授权限列表）、`acl_configured`（只读身份是否已配置 ACL）、`can_write`（是否持有任一写权限）、`role`（`admin` / `device`（已授权写）/ `readonly`）。

**高风险接口限流（E5）**：共享 SQLite 计数（迁移 028 `rate_limit_events`，同一 Volume `app.db` 多进程/多实例共享窗口；`BEGIN IMMEDIATE` 事务内清理过期/计数/插入），按 `身份 + 动作 + 设备` 隔离；只读 GET/心跳/轮询不经过限流。超限返回 429 `TSB_RATE_LIMITED`，拒绝事件随既有审计中间件入账。未 configure 的进程退回进程内存固定窗口兜底（单测隔离/降级）。阈值为 `app/ratelimit.py` 常量：

| 动作键 | 覆盖接口 | 窗口 / 上限 |
| --- | --- | --- |
| `auth.login` | 独立部署密码登录 | 300s / 20 次（失败锁定另见既有失败计数） |
| `device.dispatch` | 查询类 dispatch（note/power_info/app_list/fs_list/fs_tree/album_list/screenshot 等 view 动作） | 60s / 30 次 |
| `device.install` | install dispatch、磁力下发、任务重试、下载 Job 重试 | 60s / 12 次 |
| `device.danger` | dispatch 危险动作（reboot/shutdown/app_uninstall/app_exit/fs_delete/fs_move） | 60s / 10 次 |
| `device.token_rotate` | 设备 Token 重置 | 600s / 5 次 |
| `device.transfer_write` | 传输创建/暂存/完成/取消/清理 | 60s / 30 次 |
| `device.bundle_write` | 合集预览/创建/取消/重试/复核放行 | 60s / 10 次 |

### 安装包格式与 NSZ 转换（2026-12-22 设计定稿；ADR 见 `docs/15` §14）

> 背景：目录中大量本体/补丁以 NSZ 分发（外层 PFS0，内含压缩 NCA 即 NCZ）；设备内置安装器只吃标准 PFS0 NSP，不感知 NCZ。第一版闭环走**平台侧预转换保底**：BT 完成后平台把 NSZ 转成标准 NSP 入暂存，再沿用现有 `PUSH` 下载 + 内置安装器；设备端不做解压。
>
> **落地状态（2026-12-22，迁移 020）**：阶段 A 已在平台侧落地——格式识别、NSZ→NSP 转换（整包 zstd 流 + `NCZBLOCK` 块表）、AES-CTR 段重加密、NCA SHA-256 校验、失败清理、重试与现有票据/PUSH 链路集成；直通 NSP 行为不变。设备端流式安装（阶段 C）未在本轮改动。以下为落地契约口径。

- **下载 job 字段**（`device_download_jobs`，迁移 020 + 021 落地）：

| 字段 | 含义 | 取值 |
| --- | --- | --- |
| `source_format` | 下载源容器格式 | `nsp` / `nsz` / `xci` / `xcz` / `unknown` |
| `converted_format` | 转换产物格式 | `nsp` / 空（直通） |
| `convert_state` | 转换子状态 | `none` / `pending` / `converting` / `done` / `convert_failed` |
| `convert_error` | 转换失败错误码 + 摘要（不含密钥/URL/票据明文） | 见下表 |
| `convert_mode` | 转换路径（迁移 021） | `after_download`（下载完成后整包转换）/ `streaming`（边下边转） |
| `convert_progress` | 流式转换进度（0.0–1.0，迁移 021） | 实数 |
| `convert_bytes` / `convert_total` | 已重建 / 总产物字节（迁移 021） | 整数 |
| `convert_started_at` | 阶段 B 进入 converting 的 epoch 秒（迁移 022） | 整数或 `null`；终态/失败/回退/重试重置时清空 |
| `convert_eta_sec` | 转换剩余秒数估算（迁移 022） | 仅 `converting` 且进度 >0 时为整数（`elapsed/progress*(1-progress)`，上限 24h 向下取整），否则 `null` |
| `source_sha256` / `product_sha256` | 源 NSZ 与产物 NSP 摘要 | hex，空值允许 |
| `product_path` | 产物 NSP 相对数据根路径（直通时为空） | 路径，供票据签发与重试清理 |

- **状态机**：`downloading → converting → dispatching → dispatched → installing → done/failed`；直通 NSP 跳过 `converting`。阶段 B（边下边转）在 `downloading` 期间于后台线程按连续前缀增量转换，产物就绪后直接签票据；流式失败/超时/块表回退 `after_download`，下载完成后走阶段 A 整包转换。转换失败进入 `convert_failed`，可重试回 `pending`；终态/过期按现有票据撤销与脱敏口径（D22/D24）。`install` 分发接口契约不变：`nsp_url` 仍指向标准 NSP 直链（转换产物），设备侧无格式感知。
- **接口**：
  - `GET /api/device-download-jobs?device_id=`（admin）：返回上述全部字段（见 §接口清单）。
  - `POST /api/device-download-jobs/{job_id}/retry`（admin/INSTALL）：仅 `state=failed` 且 `convert_state=convert_failed` 的任务可重试；清空陈旧产物并取消在途流式线程，回到 `converting/pending`，由下一轮转换重跑；其他状态返回 `409 TSB_CONVERT_RETRY_NOT_ALLOWED`。请求体 `{confirmed: true}`；限流 `device.install`；审计沿用既有 job 重试口径。
  - `GET /api/device-download-jobs/{job_id}/timeline`（admin/只读，设备 `view` 权限；不可见 404 防 IDOR；匿名 401）：任务五阶段只读时间线。`job`：`id/title/state/error/created_at/updated_at`；`stages[]`：`stage(download/convert/dispatch/install/cleanup)/label/started_at/finished_at/duration_ms/status(ok/failed/skipped/running)/bytes/rate_bps/retries/reason/note/derived`；`totals`：`total_duration_ms/download_bytes/download_rate_bps/convert_duration_ms/convert_mode/install_rc/task_retries/job_retries/retries_total`。事件落迁移 032 `device_job_stage_events`；历史/缺事件用既有时间锚点派生兜底并标 `derived=true`，锚点缺失 `null` + `note`，不伪造时间；`retries_total = device_tasks.retries + job 级 retry 事件计数`。

- **错误码（已落地）**：

| 错误码 | HTTP | 含义 |
| --- | --- | --- |
| `TSB_CONVERT_FORMAT_UNSUPPORTED` | 400 | 容器格式不支持（未知扩展名、未开放的 XCI/XCZ、不识别的段加密类型等） |
| `TSB_CONVERT_NCZ_HASH_MISMATCH` | 409 | 重建 NCA SHA-256 与文件名前缀校验不符，产物不予采用 |
| `TSB_CONVERT_KEY_MISSING` | 500 | 预留：转换器需要的密钥未注入（当前默认路径不依赖平台持有 prod.keys） |
| `TSB_CONVERT_INSUFFICIENT_SPACE` | 507 | 暂存/产物空间不足，转换前水位检查失败 |
| `TSB_CONVERT_DECOMPRESS_ERROR` | 500 | zstd 解压/段结构解析失败（NCZ 损坏或结构不支持） |
| `TSB_CONVERT_STREAM_TIMEOUT` | 504 | 流式等待下载前缀超时；流水线回退阶段 A 整包转换 |
| `TSB_CONVERT_CANCELLED` | 499 | 流式转换被取消（任务撤销/重试）；流水线回退阶段 A |
| `TSB_CONVERT_STREAM_FALLBACK` | 400 | 流式路径不支持的变体（如 `NCZBLOCK` 块表）；流水线回退阶段 A |

- **失败回退**：转换失败/哈希不符/空间不足时**保留源 NSZ**，不产生半成品 NSP；允许重试重跑转换；连续失败转报错/人工。转换成功但设备安装失败按现有安装失败口径回写，源 NSZ 与产物 NSP 暂存保留到超时清理。
- **凭据边界**：设备本地 `/switch/prod.keys`、`/switch/title.keys` 不上传平台；平台转换器若需密钥，只从环境变量或只读 secret 文件注入（解压重建所需段密钥已内嵌 NCZ，默认路径不依赖平台持有 prod.keys）；密钥不入库/日志/文档示例/提交历史。

### 设备文件传输（D1，2026-12-22；实现见 `docs/17` §D1）

> 方向：`upload` = 设备 → 平台（从 SD/相册拉到平台，admin 再下载到本机）；`download` = 平台 → 设备（admin 选本机文件暂存后，设备下载到 SD）。传输票据 `tsbt_<32 位>` 仅 SHA-256 哈希入库，明文只在创建响应与设备待办负载下发一次；**TTL 2 h**（`_TRANSFER_TTL_SEC`），过期/终态拒绝继续写入，终态清空票据哈希。票据绑定 `device_id` + `device_task_id`（迁移 018）；设备端点按设备隔离，token 不匹配拒绝。设备端点走 `X-Device-Token` 自鉴权；管理端点沿用 admin/只读身份，只读账号创建/取消/清空已结束返回 403。

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/devices/{device_id}/transfers` | admin/只读 | 本设备最近 100 条传输记录（方向/路径/大小/进度/SHA-256/状态/错误/过期） |
| POST | `/api/devices/{device_id}/transfers` | admin | 创建传输 `{direction:"upload"\|"download", device_path, file_name?, confirmed?}`；未注册设备 404；路径含 `..`/分隔符/控制字符 400；受保护路径（密钥、`remote.conf`、boot、sysmodule 自身）须 `confirmed=true`，否则 400 `TSB_CONFIRM_REQUIRED` |
| PUT | `/api/devices/{device_id}/transfers/{id}/staging?offset=` | admin | 平台→设备暂存分片追加（原始字节，单分片 ≤16 MiB，总量 ≤512 MiB）；偏移不连续 409 `TSB_TRANSFER_OFFSET`；逐分片不入审计 |
| POST | `/api/devices/{device_id}/transfers/{id}/stage/complete` | admin | 暂存分片写满后校验大小/SHA-256 并原子落位，设备待办随即可见 |
| POST | `/api/devices/{device_id}/transfers/{id}/cancel` | admin | 取消传输，请求体 `{"confirmed": true}`；终态不可再写；清理暂存分片 |
| POST | `/api/devices/{device_id}/transfers/clear-finished` | admin | 清空本设备已结束（`done/failed/canceled`）传输记录及暂存目录，请求体 `{"confirmed": true}`（缺省 400 `TSB_CONFIRM_REQUIRED`）；进行中任务保留；未注册设备 404；写审计 `device.transfer.clear_finished` |
| GET | `/api/devices/{device_id}/transfers/{id}/download` | admin | 下载已完成的设备→平台文件（`Range` 206，`no-store`，写审计 `device.transfer.download`） |
| GET | `/api/devices/me/transfers` | 设备 | `X-Device-Token` 鉴权，返回本设备未终态、未过期且（download 方向）暂存就绪的待办 |
| POST | `/api/devices/me/transfers/{id}/report` | 设备 | 回写 `{state, progress?, size?, sha256?, result_msg?}`；`state ∈ queued/downloading/uploading/done/failed/canceled`；`done` 时平台复核大小/SHA-256，不一致置 `failed`；过期 410 |
| POST | `/api/devices/me/transfers/{id}/upload?offset=` | 设备 | 设备→平台分片追加（原始字节，≤16 MiB）；偏移不连续 409，响应体 `progress` 为平台期望偏移（已落盘字节数）供设备回退重试 |
| GET | `/api/devices/me/transfers/{id}/file` | 设备 | 平台→设备暂存文件流式下发（`Range` 206/416），设备侧续传到临时文件并校验后原子替换 |

**网关白名单说明**：设备自鉴权路径（`/api/devices/me/transfers...`）与现有 `/me/tasks`、`/me/heartbeat` 同口径，由 Service 内独立设备 token 校验，不套用用户会话/网关签名；adep 网关已在 `isBoxPublicPath` 放行这些 `/api/devices/me/...` 设备出站路径（adep commit `d8aa0e701f30c4fa25ad77c8ff243eba9e9382f3`，Gitea main 经 CI 部署生产 Hub）：`GET /me/transfers`、`POST /me/transfers/{数字}/report`、`POST /me/transfers/{数字}/upload`、`GET/HEAD /me/transfers/{数字}/file`（file 端点保留 Range/206/416 透传，查询串按 pathname 精确匹配）。管理端点 `/api/devices/{id}/transfers...` 沿用现有已鉴权 `/api/devices/*` 路由，网关未新增匿名放行；公开读不开放传输文件下载。

### 设备端稳定性与安全（D5，2026-12-22；设计见 `docs/15` §13）

> 设备 sysmodule v38 的出站 HTTPS 证书校验与空闲轮询退避在设备侧实现，平台接口契约不变：
> - **TLS 校验**：`remote.conf` `tls_verify=on|off|auto`（默认 `auto`，SD 存在 CA bundle 才开启）、`ca_bundle_path`（默认 `/switch/agent/ca-bundle.crt`）；开启时平台域名证书须链到 bundle 内根 CA，否则握手失败。设备 RTC 时间明显偏差会导致证书有效期校验失败。
> - **空闲退避**：任务线程基值 4 s / 上限 60 s、传输线程基值 5 s / 上限 60 s，空闲指数翻倍；心跳响应带 `wake:true` 或 `command` 时立即回基值。平台侧 `/me/tasks`、`/me/transfers` 为只读 GET，无副作用。
> - **保活 R&D**：sysmodule 上下文无可用的系统级睡眠/唤醒接口（证据见 `docs/15` §13.16；2026-12-22 二次评估固化 §13.23：远程保活游戏结构性不可行，前台保活不立项），不提供「远程保持唤醒」开关。

### 设备活动事件与通知自动化（D4，2026-12-22；实现见 `docs/17` §D4）

> Webhook 地址/机器人 token 只从环境变量 `TSB_FEISHU_WEBHOOK` 或 `config.toml` `[alert].feishu_webhook` 读取，**不入库、不在 API 回显完整地址、不写入日志**；接口只回显 `webhook_configured` 布尔。事件落 `device_events` 表，投递结果随事件记录；推送失败不影响主流程（异常吞掉，事件标 `failed`，日志/事件文案脱敏）。

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/settings/notify` | admin/只读 | 通知与自动化配置只读回显：`enabled/on_install/on_device_state/on_transfer/on_screenshot_fail/rate_limit_per_minute/dedup_window_sec/retry_failed/max_retries/timeout_cleanup_sec/on_install_done_action/retry_devices/retry_actions/retry_window_sec/retry_max_concurrent/webhook_configured`；不含 Webhook 地址 |
| POST | `/api/settings/notify/test` | admin | 用已配置 Webhook 发一条测试通知；返回 `{ok, delivery, message}`（`delivery ∈ sent/unconfigured/failed`）；写审计 `notify.test`；只读账号 403 |
| GET | `/api/devices/{device_id}/activity?limit=20` | admin/只读 | 设备最近活动事件时间线（重要事件，非原始任务流水账）；未注册设备 404；返回 `{items:[{id,event_type,level,message,detail,delivery,created_at}],total,limit}` |

**事件类型与分类开关**：`install_done`/`install_failed`（`notify.on_install`）、`device_online`/`device_offline`（`notify.on_device_state`）、`transfer_done`/`transfer_failed`（`notify.on_transfer`）、`screenshot_failed`（`notify.on_screenshot_fail`）；另有 `auto_action`（自动化动作已下发）、`notify_test`（测试通知）。

**投递结果 `delivery`**：`sent` 已推送；`unconfigured` 未配置 Webhook；`disabled` 通知总开关关闭；`skipped` 分类未订阅；`deduped` 去重窗口内重复；`rate_limited` 触达每分钟上限；`failed` 发送异常（文案脱敏）。**落库口径（D41/r88）**：除 `device_crash` 外，窗口内 `deduped` 事件仍写一行 `device_events`；`device_crash` 窗口内重复项不再落 deduped 行（`notify(persist_deduped=False)`，返回仍标 `delivery=deduped`、`id=None`），首次 `sent`、窗口过后可重新 `sent`，避免设备按心跳重发导致事件表无限膨胀。

**自动化规则设置键（经 `PUT /api/settings` 写入）**：

| 键 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `notify.enabled` | bool | true | 事件通知总开关 |
| `notify.on_install` | bool | true | 安装完成/失败订阅 |
| `notify.on_device_state` | bool | true | 设备上线/离线订阅 |
| `notify.on_transfer` | bool | true | 文件传输完成/失败订阅 |
| `notify.on_screenshot_fail` | bool | true | 截图失败订阅 |
| `notify.rate_limit_per_minute` | int 1–600 | 20 | 每分钟外发上限 |
| `notify.dedup_window_sec` | int 10–3600 | 600 | 同去重键重复事件抑制窗口 |
| `notify.device_offline_cooldown_minutes` | int 30–10080 | 360 | 设备离线通知冷却（分钟）。维护巡检 `device_offline` 与可观测性离线 `device_alert` 共用去重键 `offline:{device_id}`，冷却窗口内不重复外发；离线告警提醒间隔取 `max(alert.device_cooldown_minutes, 本值)`；离线恢复文案为「设备恢复在线（心跳恢复）」 |
| `automation.retry_failed` | bool | false | 失败任务自动重试开关；**默认不回放历史 failed**。开启（或开启期间调整范围）须请求体带 `confirmed=true`，否则 400 `TSB_CONFIRM_REQUIRED`；开启时落库策略快照 `automation.retry_snapshot_at`，早于快照的失败任务不自动重派；开/关均写审计 `settings.retry_failed_enabled` / `settings.retry_failed_disabled` |
| `automation.max_retries` | int 0–5 | 1 | 单任务最大自动重试次数；`device_tasks.retries` 计数，达到上限不再重派 |
| `automation.retry_devices` | str[] | `[]` | 重试设备白名单；空 = 全部设备；元素须为合法设备 ID 形状 |
| `automation.retry_actions` | str[] | `[]` | 重试动作白名单；空 = 默认仅安全动作 `power_info/app_list/fs_list/fs_tree/album_list/screenshot/fs_mkdir`。`install/reboot/shutdown/app_uninstall/app_exit/fs_delete/fs_move` 禁止自动重派，写入即 400 |
| `automation.retry_window_sec` | int 0–86400 | 0 | 重试时间窗：>0 只重派最近 N 秒内失败的任务；0 = 仅重试策略快照之后新失败的任务（不回放历史） |
| `automation.retry_max_concurrent` | int 1–20 | 2 | 在途重试任务并发上限；巡检时按 `dispatched/downloading/installing 且 retries>0` 计数，超出预算本轮不再重派 |
| `automation.timeout_cleanup_sec` | int 0–86400 | 1800 | 非终态任务超时阈值；0 = 关闭；超时置 `failed` 并记事件 |
| `automation.on_install_done_action` | enum `none`/`shutdown` | `none` | 安装成功后自动动作；默认关闭；切到 `shutdown` 须 `confirmed=true` 并写审计 `settings.auto_shutdown_enabled`；恢复 `none` 写独立审计 `settings.auto_shutdown_disabled`；自动下发的关机任务走既有二次确认门禁并写审计 `device.auto_shutdown` |

**自动重试错误分类（fail-closed，`app/retry_policy.py`）**：先命中不可重试黑名单（`nomem/out of memory/内存不足/rc=-5`、`ticket/票据/expired/过期`、`permission/denied/forbidden/权限`、`invalid/参数错误/bad request`、`not found/不存在`、`already/已安装`）即不重试；再命中瞬时白名单（`timeout/timed out/超时`、`offline/离线/unreachable/network/connection/reset/断连`）才放行；其余未知失败默认不重试。`note` 纯备注不重试。

### 设备可观测性与告警（E4，2026-12-23；工作区落地，待主代理部署验收）

> 只读指标聚合与告警规则，复用既有通知渠道（飞书/Webhook）、去重/限流/脱敏、审计与权限模型；不重写既有队列/重试逻辑。聚合响应不返回票据、命令、URL 敏感参数或 token；失败原因文本经 `crash_reports.redact` 脱敏截断。无时间序列历史处明确返回空值/口径说明，不伪造数据。

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/devices/metrics?device_id=&window_hours=&limit=` | admin/只读 | 窗口聚合：`tasks`/`download_jobs`（`total/done/failed/other/success_rate/success_rate_denominator/failure_reasons`）、`transfers`（`by_direction`/`total`，`avg_rate_bps/peak_rate_bps`，样本口径备注）、`conversion`（`sample_count/avg_duration_sec/median_duration_sec/max_duration_sec/in_flight/convert_failed/peak_memory_rss/memory_sampling`）、`storage`（`points/latest/sample_count`）、`timeline`（`items/total/limit`，离线/上线/崩溃事件）；`device_id` 空=全局；`window_hours` 1–720，`limit` 1–200；设备 ID 形状非法 400 `TSB_INVALID_REQUEST` |
| GET | `/api/devices/alerts` | admin/只读 | 告警状态只读：`enabled/webhook_configured/active/active_count/silenced/last_check/events`；不触发评估 |
| POST | `/api/devices/alerts/check` | admin | 立即执行一轮告警评估（规则同后台 5s 巡检）；返回 `enabled/active/active_count/silenced/events/checked_at`；写方法由网关/会话鉴权收口，只读 403 `TSB_FORBIDDEN_READONLY` |

**聚合口径**：
- **成功率**：分母 = 窗口内 `done + failed` 终态任务/Job；分母为 0 时 `success_rate=null`、`success_rate_denominator=0`，不臆造比率。`failure_reasons` 按「可重试瞬时 / 不可重试确定性 / 未知」分类桶 + 脱敏短原因聚合，附最多 20 个原任务/Job ID 便于下钻。
- **传输速度**：基于终态记录的字节/耗时估算；`avg_rate_bps=总字节/总耗时`，`peak_rate_bps=单条记录内字节/耗时最大值`。平台未做秒级时间序列采样，无实时速率曲线；进行中记录耗时不完整，不计入均值。
- **转换耗时**：`convert_state=done` 且 `convert_started_at` 非空的 Job，耗时 = `updated_at - convert_started_at`；返回均值/中位/最大值与样本数。**峰值内存**：转换器当前未持久化 RSS 历史，`peak_memory_rss=null`、`memory_sampling="none"`，接口不填伪造数值。
- **存储趋势**：`device_storage_snapshots` 表（迁移 024），心跳上报 `sd_free/sd_total/sd_mounted` 时落快照；同值且 10 分钟内不重复灌水。迁移时为历史设备回填一条当前状态快照；回填点之前无历史序列。
- **事件时间线**：复用 `device_events`，类型含 `device_online/device_offline/device_crash/device_crash_parse_failed`；按时间倒序、`limit` 上限 200，附窗口内总数。

### I2 平台与设备健康面板（2026-12-24；本地门禁通过，待发版）

> 只读聚合视图，集中呈现版本/构建、迁移状态、在线率、任务/Job 成功率、转换耗时与峰值内存、存储与日志体积趋势。**仅管理员可见**（`_require_admin`）：匿名 401 `TSB_AUTH_*`、只读身份 403 `TSB_FORBIDDEN_READONLY`、管理员 200。接口只读：不写库、不改 settings、不向设备下发命令；响应不含 token/secret/票据/密钥字段。

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/health-panel` | admin | 平台与设备健康只读聚合；任务/Job/转换/存储窗口近 24h；`device_latency` 窗口由 `?window_min=` 控制（默认 30、钳制 1–1440 分钟）；所有缺失段落返回 `null` + `reason/note`，不伪造计数/比率/字节 |

**响应结构**：

| 段落 | 字段 | 口径 |
| --- | --- | --- |
| `version` | `version`、`build.ref/commit/time` | `version` = 包版本 `app.__version__`；`build.*` 读 `TSB_BUILD_REF/COMMIT/TIME` 环境变量（Dockerfile ARG 注入），缺省 `dev/unknown`；与 `/healthz` 同源 |
| `migrations` | `applied_count`、`latest_applied`、`applied_versions`、`code_count`、`missing_in_db`、`extra_in_db`、`status`、`reason` | `schema_migrations` 已应用清单 vs `MIGRATIONS_DIR` 代码内置迁移清单集合差异；`status ∈ ok/behind/ahead`；`behind`=代码有未应用，`ahead`=库有代码包已无文件；落后/超前附 `reason` |
| `devices` | `total/online/offline/online_rate`、`reason`、`note` | 读 `devices.status`（心跳上线 / 巡检置离线，非实时 ping）；无设备记录时 `online_rate=null` + `reason` |
| `tasks` / `download_jobs` | `total/done/failed/other/success_rate/success_rate_denominator/failure_reasons` | 复用 `observability.metrics()` 既有聚合，窗口近 24h；分母为 0 时 `success_rate=null` |
| `conversion` | `sample_count/avg_duration_sec/median_duration_sec/max_duration_sec/in_flight/convert_failed/peak_memory_rss/memory_sampling` | 复用 `_aggregate_conversion`；`peak_memory_rss` 为进程级 `ru_maxrss` 上界，历史任务无采样 → `null` + `memory_sampling="none"`，不伪造 |
| `device_latency` | `window_min/samples/note/current_firmware/by_firmware/poll_gap/time_sync/time_sync_note/phases{dispatch_to_pickup,pickup_to_report,total}`；每阶段 `p50_sec/p95_sec/max_sec/sample_count/real_anchor_count/proxy_anchor_count/real_p50_sec/proxy_p50_sec/note` | J2/K1/L1 设备通道延迟（只读）：窗口按 `created_at` 计入；`total`=`reported_at−created_at`（终态 done/failed，在途无 `reported_at` 不计入）；`dispatch_to_pickup` 优先 `picked_at−created_at`（真实锚点，设备 v49+ 回包带回 `picked_at`，平台按 `device_now` 折算时基后落库；迁移 035），缺 `picked_at` 的旧任务回退 `updated_at−created_at`（代理锚点，多轮上报偏晚仅供粗略参考），真实/代理样本数分列不混算；`pickup_to_report` 同理取 `reported_at−picked_at` 或 `reported_at−updated_at`；锚点缺失或差值 <0 不进该阶段样本（越界/偏差 >1h 的 `picked_at` 整条丢弃，不写假数据）；`poll_gap`（`poll_gap_sec` 汇总 p50/p95/max/样本数）反映设备端「上次取任务回包→本次取任务」间隔，用于验证空闲退避；`by_firmware` 来自派发时固件快照（迁移 034，旧行归 `unknown`，不回填）；窗口内无终态任务时 `samples=0`、各阶段 `null` + `note`，不回填历史/不估算 |
| `channel_health` | `window_min/window_note/thresholds/summary{ok,sleeping,suspect,backlog}/baseline{window_min,summary,differs,changed[],note}/devices[{device_id,hostname,firmware,state,reason,explain,suggestion,last_seen_age_sec,poll_gap{p50_sec,p95_sec,max_sec,recent_max_sec,last_sec,sample_count,budget_sec},pickup_p50_sec,report_p50_sec,report_samples,pending_count,pending_oldest_sec,consecutive_anomalies}]/note` | M1 通道健康分类（只读）：`thresholds` 用短键（`gap_budget_sec/suspect_gap_sec/sleep_gap_sec/stale_last_seen_sec/backlog_report_sec/min_samples/alert_enabled/alert_cooldown_minutes`，无 `channel.` 前缀，默认值来自 `channel.*` settings）；`sleeping`＝心跳不新鲜（`status≠online` 或 `last_seen_age>stale_last_seen_sec`）且有停摆证据（**该设备最近一次 `poll_gap`（不限窗口，最多 20 个样本）≥ `sleep_gap_sec`**，或有派发任务等待 ≥5min），典型成因是主机休眠/idle 导致轮询暂停，唤醒后自愈；心跳不新鲜但无停摆证据保守判 `suspect`（`explain` 用独立文案「心跳已过期且未见轮询停摆证据…」，绝不写成「心跳新鲜」）；`backlog`＝心跳新鲜且回包 p50 超 `backlog_report_sec`（样本 ≥`min_samples`，且拾取未超 `suspect_gap_sec`；v48 无 `picked_at` 时以 `updated_at` 代理锚点）或有任务等待超 3×预算；`suspect`＝心跳新鲜但轮询间隔 p50/max 超 `suspect_gap_sec`（=3×预算）或连续超预算样本 ≥`min_samples`；其余 `ok`。`poll_gap` 的 `p50/p95/max/last/sample_count` 是**窗口口径**，`recent_max_sec` 是不限窗口的最近样本最大值（供休眠证据与「窗口外最近一次 Xs」展示；O2 QA 修复：1848s 休眠 gap 落出 30min 窗口后曾被降级成 suspect）。`poll_gap.budget_sec` 为设计预算（长轮询 wait 18s + 退避 cap 10s = 28s）。**语义按窗口**（P2 起显式回带）：`window_note` 是给人看的窗口说明——30 分钟窗口=「当下现场，告警与前端提示同窗口」，其他窗口=「该时间尺度的历史统计、不是当下现场，已恢复的历史休眠/停摆间隔（如 1848s 轮询暂停）也会被计入而显示 suspect，判断当前是否正常请对照 30 分钟窗口」；`window_min` 按 1–1440 分钟钳制（与 `device_latency` 一致）。请求窗口 ≠30 分钟时额外回 `baseline`：同一时刻 **30 分钟窗口**的 `summary`、`differs`（是否存在状态不同的设备）、`changed[{device_id, window_state, baseline_state}]` 与一句 `note`，用于说明「差异来自窗口之外的历史样本，不代表当前故障」，避免把大窗口结论误读成故障；30 分钟窗口自身不带 `baseline`。默认 30 分钟反映「当下」现场，前端（Settings/Devices）与告警固定用 30 分钟；生产实例长期存在历史 1848s 休眠 gap，故 `?window_min=1440` 会稳定返回 `suspect:1` 而 30 分钟返回 `ok:1`——这是窗口语义而非回归 |
| `channel_trend` | `days/timezone/day_range{start,end}/empty/buckets[{day, devices[{device_id, state_counts{ok,sleeping,suspect,backlog}, sample_count, shares{…}, poll_gap{p50_sec,p95_sec,sample_count}, time_sync{offset_sec,sample_count}}], state_counts, sample_count, shares, poll_gap, time_sync}]/note` | Q2 通道健康趋势（只读诊断，不触发通知/不改 settings）：查询参数 `?days=` 1–30，默认 7，越界钳制；**按 `Asia/Shanghai` 自然日切桶**（存储为 epoch 秒/UTC，跨日边界以上海 00:00 为准，UTC 16:00 = 上海次日 00:00）。**口径选样本占比而非停留时长**：历史心跳明细不落库（`devices.status/last_seen_at` 仅当前快照，无时间序列），无法还原任一天处于 sleeping/suspect 的时长；故以 `device_tasks` 历史行为样本，逐条复用 `channel.*` 阈值归入四态，`shares`=该类样本数/当日已归类样本数（份额和为 1，未归类样本不进分母）。日桶内：`poll_gap` 给 p50/p95/样本数，`time_sync` 给 `clock_offset_sec` 日中位数/样本数；`devices` 为每设备日明细，外层为当日跨设备聚合。**证据与局限**：① `sleeping` 只由 `poll_gap ≥ sleep_gap_sec` 的停摆间隔证据推导，不能区分真休眠与断网重试，也不代表休眠停留时长；② 心跳过期但无停摆证据的 `suspect_stale` 现场在历史序列中不可复现（无历史心跳快照）；③ `backlog` 的「派发任务久等」分支因在途任务历史快照不可得，趋势口径只看回包 p50；④ 无样本的日期不出桶，不补 0、不回填、不估算；整段区间无样本时 `buckets=[]`、`empty=true` + 人话空态 note。阈值与 `channel_health` 同源（`channel.*` settings），趋势纯展示/诊断 |
| `device_latency.time_sync` | `offset_sec/abs_max_sec/sample_count/last_at/status/thresholds{notice_sec,warn_sec}/note`（无样本时 `time_sync=null` + 同级 `time_sync_note`） | N1 设备时钟偏差（只读）：`offset_sec` = 窗口内 `clock_offset_sec`（`server now − device_now`，带符号秒，正=设备慢于服务器）的**中位数**，`abs_max_sec` 为最大绝对偏差；`status`：`|offset_sec| < notice_sec` → `ok`、`< warn_sec` → `notice`、`≥ warn_sec` → `warn`（阈值来自 settings `clock.notice_sec=5` / `clock.warn_sec=120`，可调）；`clock_offset_sec` 在任务回包时按设备上报的 `device_now` 计算并落 `device_tasks.clock_offset_sec`（迁移 036）；旧固件（v48 及更早不报 `device_now`）/旧行该列 NULL，**不回填、不计入样本**，窗口内无样本时 `time_sync=null` + `time_sync_note`；|offset| > 1h 的异常样本按 L1 既有策略整条丢弃（锚点连同 offset 都不写）。`channel_health.devices[]` 另带 `clock_offset_sec/clock_status/clock_sample_count`（该设备窗口内最近 50 个样本）供设备页小字提示。告警：仅 `warn`（`|中位偏差| ≥ warn_sec` 且 24h 窗口样本 ≥2）触发，去重键 `device_clock_skew:{device_id}`，冷却 `clock.alert_cooldown_minutes`（默认 720 分钟=12h），恢复发 resolved「设备时钟偏差恢复正常（|偏差| 回到阈值内）」。前端展示：Settings 健康面板延迟卡「设备时钟偏差」行（带符号秒+等级标签+样本数+最大偏+一句人话），Devices 通道提示小字；健康面板统计卡下另有一行「设备健康口径」把 `device_offline`（离线≠链路故障）/通道健康（休眠中·可疑）/`time_sync`（RTC 差值、不影响延迟统计）统一解释 |
| `storage` | `points/latest/sample_count`、`daily[{day,free_avg,free_min,point_count}]` | 复用 `_aggregate_storage` / `_query_storage_daily`；无快照样本时 `points=[]` |
| `logs` | `cached_devices/available/failed/total_tail_bytes/total_tail_lines/entries[]`、`reason` | 进程内 `diag_log_cache` 缓存汇总（不含日志原文）；缓存随进程重启清空、不落盘；无缓存条目时字节/行数为 `null` + `reason` |
| `backup` | `enabled/last_success_at/last_age_sec/last_size_bytes/last_integrity/status/retention_kept/note` | T3 备份健康只读汇总（不写 settings、不触发备份、不新增线程）：`status ∈ ok/stale/failed/disabled`；`enabled=false` → `disabled`；最近一次尝试晚于最近成功（`last_failed_at > last_success_at`，含从未成功但有失败）→ `failed`；有成功记录但距今 > 2 × `interval_minutes` → `stale`；启用且有成功且在 2 个间隔内 → `ok`；启用但无任何 state（尚未完成首轮）→ `status=null`、字段 null + note，不伪造。`last_age_sec` = 当下距最近成功秒数；`retention_kept` = 当前备份目录内保留份数；`note` 为一句人话 |

**口径约束**：不引入新依赖；不返回 settings 敏感键；日志体积仅反映进程内诊断缓存（非设备全量日志）。前端面板在 `/settings`，只读身份 403 后整体隐藏，面板本身无写操作入口。


**告警规则与阈值（经 `PUT /api/settings` 写入；默认保守不刷屏）**：

| 键 | 类型 | 默认 | 范围 | 说明 |
| --- | --- | --- | --- | --- |
| `alert.device_enabled` | bool | true | — | 设备告警总开关；关闭后不推送，激活项保留 |
| `alert.device_offline_after_sec` | int | 90 | 30–3600 | 心跳超时判离线阈值；可观测性告警与维护巡检 `device_offline` 共用同一阈值（维护巡检已读取该设置） |
| `alert.device_storage_free_mb` | int | 2048 | 0–10^6 | SD 剩余空间低于阈值告警；0 = 关闭存储水位规则；剩余 <10% 总量级别升 `critical` |
| `alert.device_convert_fail_rate` | float | 0.5 | 0–1 | 转换失败率阈值；样本数不足 `alert.device_min_samples` 不评估 |
| `alert.device_min_samples` | int | 3 | 1–100 | 失败率/耗时异常规则的最小样本数 |
| `alert.device_convert_duration_sec` | int | 1800 | 0–86400 | 转换平均耗时异常阈值；0 = 关闭耗时规则 |
| `alert.device_consecutive_failures` | int | 3 | 1–50 | 连续失败任务数阈值（最近 N 条开头连续 failed） |
| `alert.device_cooldown_minutes` | int | 30 | 1–1440 | 同告警冷却/提醒窗口；窗口内不重复外发 |
| `alert.device_silenced` | str[] | `[]` | 合法告警键 | 静默名单；命中告警落状态但不推送，前端标「已静默」 |

**状态与恢复语义**：激活/已发送状态持久化在 settings `device_alert.state`（结构对齐既有 `AlertService` 的 `active/sent/last_check`）；条件消除后标记 `resolved` 并记事件；去重键 = 告警键；外发走 `NotificationService.notify`（事件类型 `device_alert`，复用 `on_device_state` 订阅与既有限流/去重/脱敏）。无通知配置时仅落事件记录，不阻断指标 API。离线类告警（`offline:{device_id}`）使用长冷却 `notify.device_offline_cooldown_minutes`（默认 360 分钟，替代原 30 分钟重复提醒），并与维护巡检的 `device_offline` 共用去重键与冷却窗口，心跳抖动时最多在该窗口内推送一次；恢复事件文案为「设备恢复在线（心跳恢复）」。

**一键重试（复用既有路由，不新增重试入口）**：任务重试沿用 `POST /api/devices/{device_id}/tasks/{task_id}/retry`（`{confirmed:true}`，缺确认 400 `TSB_CONFIRM_REQUIRED`；非失败 400 `TSB_INVALID_REQUEST`；达上限 400 `TSB_RETRY_LIMIT_REACHED`；确定性失败 400 `TSB_TASK_NOT_RETRYABLE`）；下载 Job 重试沿用 `POST /api/device-download-jobs/{job_id}/retry`。仅可重试失败项可触发；`reboot/shutdown/app_uninstall/app_exit/fs_delete/fs_move` 等危险动作不在自动/一键重试白名单内，服务端强制校验，不信任前端。

### I3 多设备接入向导（2026-12-24；本地门禁通过，待发版）

> 设备页「接入新设备」向导：专属 conf 占位模板、部署包下载入口、SD 写入步骤、连通性自检。模板/响应/审计/日志均不回显真实 token 或 token 哈希；只读身份可看向导说明，不可下载写产物。

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/devices/onboarding/template` | 已登录（只读可见） | 设备无关向导载荷：conf 占位模板、字段说明、SD 步骤/文件清单、错误码排查、Token 获取说明；不含凭据 |
| GET | `/api/devices/{id}/onboarding` | 设备 `view`（只读可见） | 设备接入向导状态：`device` 摘要 + `onboarding` 自检（`waiting/connected/failed`、`last_seen_at/age_sec/firmware/machine_state/reasons/troubleshooting`）+ `bundle` 下载入口 + `config` 说明；只读，不下发命令 |
| GET | `/api/devices/{id}/onboarding/conf` | admin | 向导占位 conf 模板下载（`remote.conf.template`，token 恒为 `<DEVICE_TOKEN>`）；审计 `device.onboarding_conf_download`；匿名 401 `TSB_AUTH_*`、只读 403 `TSB_FORBIDDEN_READONLY`、未知设备 404 |

- **conf 字段**（与 sysmodule 实际解析 `confParseText` 对齐）：`platform_url / device_id / token / poll_interval_s / tls_verify / ca_bundle_path`；通用模板内 `platform_url=<PLATFORM_URL>`、`device_id=<DEVICE_ID>`、`token=<DEVICE_TOKEN>`、`poll_interval_s=<POLL_INTERVAL_S>` 占位；设备专属模板仅回填非机密的 `platform_url / device_id` 与默认 `poll_interval_s=15`，token 仍为占位符。
- **自检口径**：`last_seen_at` 为空 → `waiting`（等待心跳中）；在 TTL（45s）内 → `connected`；超时 → `failed`；`troubleshooting` 为 advisory 清单，错误码 `400`（参数/配置）/ `401`（token 无效或未生效）/ `404`（设备未注册）/ `timeout`（网络不可达 / TLS 校验失败），平台观测不到具体错误码，仅作排查指引。
- **下载复用**：部署包复用既有 `GET /api/devices/{id}/bundle`（门禁与审计 `device.bundle.download` 沿用，不新建打包逻辑）；含真实 token 的既有配置仍走 `GET /api/devices/{id}/config`（admin，审计 `device.config.download`）。向导不新增设备侧写命令。

### 定时维护与存储巡检（F3，2026-12-24；实现见 `docs/17` §F F3）

> 平台侧安全临时产物的定期清理（白名单 + 终态/过期判定 + dry-run 优先 + 二次确认门禁 + 审计），以及设备存储水位/离线巡检告警（复用既有通知/去重/冷却/审计框架，默认关闭或保守阈值）。**绝不扫描/删除**：种子源 `data/<btih>/`、`state/transfers/` 中转、`exports/` 发布产物、`state/*.fastresume`、`config/`、用户正式游戏与在途任务文件；符号链接不跟随、越界/非白名单路径拒绝并记录。全部状态落 settings（`maintenance.last_run` / `maintenance.inspect.state`），不新增 SQL 迁移（启动 `INSERT OR IGNORE` 补默认键）。

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/maintenance/status` | admin/只读 | 维护面板只读状态：`config`（当前回显设置）、`last_cleanup`（最近一轮清理摘要/模式/actor/时间戳）、`inspection`（最近巡检时间、活跃问题、设备快照列表、阈值）；不触发扫描/评估 |
| POST | `/api/maintenance/cleanup/preview` | admin | dry-run 预演（强制只读，不删任何文件）；返回候选/跳过条目（路径/范围/字节/mtime/原因）与摘要；写审计 `maintenance.cleanup_preview` |
| POST | `/api/maintenance/cleanup/run` | admin | 执行一轮清理，body `{dry_run?: bool, confirmed: bool}`；dry-run 只出报告；执行模式须 `confirmed=true`，否则 400 `TSB_CONFIRM_REQUIRED`；删除前二次复核白名单前缀/普通文件/非符号链接；写审计 `maintenance.cleanup_run` |
| POST | `/api/maintenance/inspect/check` | admin | 立即评估一轮存储水位/离线巡检；返回活跃问题、通知投递摘要与阈值；写审计 `maintenance.inspect_check` |

**清理白名单范围**：`convert_products`（`data/convert/<job_id:010d>/` 转换产物；Job 记录缺失/在途跳过，仅终态且超过保留期候选）；`cache_temp`（`cache/` 下残留临时文件 `.tmp-*` / `*.tmp` / `*.part`，非临时文件跳过）。条目报告上限 200 条；跳过原因含 `job_record_missing` / `job_in_progress` / `not_temp_file` / `within_retention` / `symlink` / `out_of_root` / `not_regular_file` 等。后台调度 tick 复用既有 `_device_jobs_loop`（5s 轮询，异常隔离不拖垮主循环）：仅当 `maintenance.cleanup_enabled` 才进入清理；后台 tick 不持有前端二次确认，**定时清理强制 dry-run**（只刷新候选摘要与 `maintenance.last_run`，不自动删除），真实删除只能经手动 `/cleanup/run`（`confirmed=true`）门禁完成；巡检仅在 `storage_enabled` / `offline_enabled` 任一开启时进入，双关时跳过评估。

**维护设置键（经 `PUT /api/settings` 写入；默认关闭或保守，旧配置兼容）**：

| 键 | 类型 | 默认 | 范围 | 说明 |
| --- | --- | --- | --- | --- |
| `maintenance.cleanup_enabled` | bool | false | — | 定期清理开关；关闭时后台 tick 不跑清理；后台 tick 固定 dry-run，真实删除走手动确认门禁 |
| `maintenance.dry_run` | bool | true | — | 清理默认 dry-run 预演模式；执行模式需前端二次确认 + 后端 `confirmed=true` |
| `maintenance.retention_days` | int | 14 | 1–3650 | 临时产物保留天数；mtime 晚于 cutoff 跳过 |
| `maintenance.cleanup_scopes` | str[] | `["convert_products"]` | `convert_products`/`cache_temp` | 清理范围白名单；非法值 400 `TSB_INVALID_REQUEST` |
| `maintenance.storage_enabled` | bool | false | — | 存储水位巡检开关；默认关闭 |
| `maintenance.storage_free_mb` | int | 2048 | 0–10^6 | SD 剩余空间低于阈值告警；0 = 关闭字节阈值 |
| `maintenance.storage_free_pct` | int | 10 | 0–100 | SD 剩余占比低于阈值告警；0 = 关闭百分比阈值 |
| `maintenance.offline_enabled` | bool | false | — | 离线巡检开关；默认关闭，复用既有离线判定/通知/冷却 |
| `maintenance.offline_after_sec` | int | 90 | 30–3600 | 心跳超时判离线阈值（巡检口径） |
| `maintenance.alert_cooldown_minutes` | int | 30 | 1–1440 | 同巡检告警冷却/提醒窗口；窗口内不重复落库/外发 |
| `media.auto_sync_enabled` | bool | false | — | J1 定时相册增量自动同步开关；**默认关闭**；开启须管理员二次确认（`confirmed=true`），审计 `media.auto_sync_enabled`/`media.auto_sync_disabled`/`media.auto_sync_config` |
| `media.auto_sync_interval_minutes` | int | 360 | 5–1440 | 触发间隔（分钟）；后台 5s 循环到期判定，`now - last_run_at >= 间隔` 才触发 |
| `media.auto_sync_subdir` | str | `""` | 规范化防穿越 | 同步子目录（留空 = 相册根）；与手动同步同口径 `_validate_subdir` |
| `media.auto_sync_limit` | int | 0 | 0–50 | 单轮同步文件数上限；0 = 不限（传给既有 `start_sync` 为 None） |

**J1 定时相册同步语义**：复用既有 5s `_device_jobs_loop`（不新起线程）；到点逐设备调用既有 `MediaSyncService.start_sync` 异步入口，复用游标去重 / dead_dirs 跳过 / 不删设备原文件。在途 `running` 设备跳过记 `in_progress` 不叠加；离线设备跳过记 `offline`，不另发告警（与既有离线巡检不双发）；触发失败不阻塞其余设备，告警走 `NotificationService` 去重键 `media_auto_sync:fail:{device_id}` 与既有冷却/限流。状态持久化在 settings `media.auto_sync.state`（`last_run_at/last_result/last_reason/devices`）。

**巡检语义**：存储水位基于 `device_storage_snapshots` 最近一条心跳快照（`sd_free/sd_total/sd_mounted`）；未挂载单列 `maintenance_storage_unmounted`；离线问题按设备心跳年龄判定。告警键 `maintenance:storage:{device_id}` / `maintenance:offline:{device_id}`，复用 `NotificationService.notify` 去重键与限流/脱敏；状态持久化在 settings `maintenance.inspect.state`（`active/sent/last_check`），触发/变更/到期提醒/恢复按既有 transition 口径，不与既有观测告警双发。

### SQLite 在线备份（§S S1）

> 平台侧 SQLite 在线备份；**不提供在线覆盖/恢复接口**，恢复为运维手工步骤（见 docs/06 备份 runbook）。仅管理员：匿名 401 `TSB_AUTH_*`、只读身份 403 `TSB_FORBIDDEN_READONLY`。

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/backups/status` | admin | 备份配置与最近一轮状态：`enabled/interval_minutes/keep_days/dir/dir_display/alert_cooldown_minutes/last_success_at/last_file/last_size_bytes/last_integrity/last_migrations/last_duration_ms/last_error/last_trigger/next_run_at/retained_count/retained_bytes/running`；只读列举备份目录，不触发备份 |
| POST | `/api/backups/run` | admin | 立即执行一轮在线备份；body `{confirmed: true}`，缺则 400 `TSB_CONFIRM_REQUIRED`；返回 `ok/file/size_bytes/integrity/migrations/user_version/duration_ms/removed`；写审计 `backup.run`；备份失败 500 `TSB_BACKUP_FAILED` |
| POST | `/api/backups/{name}/verify` | admin | 对既有备份文件只读校验（`integrity_check` + 迁移数 + `user_version` + 大小）；不改库、不改文件、不删；`name` 严格匹配 `^app-\d{8}-\d{6}Z\.db$` 且解析后须在备份目录内，拒 `..`/绝对路径（400 `TSB_INVALID_REQUEST`），不存在 404 `TSB_BACKUP_NOT_FOUND`；写审计 `backup.verify` |

**备份设置键（经 `PUT /api/settings` 写入；默认关闭/保守）**：

| 键 | 类型 | 默认 | 范围 | 说明 |
| --- | --- | --- | --- | --- |
| `backup.enabled` | bool | false | — | 定时备份开关；**默认关闭**；关闭时后台 tick 不产生备份 |
| `backup.interval_minutes` | int | 1440 | 5–10080 | 两次成功备份最小间隔（分钟）；后台 5s 循环到期判定，未到点立即返回 |
| `backup.keep_days` | int | 7 | 1–3650 | 备份保留天数（按文件 mtime / UTC 文件名时间戳）；过期的匹配文件删除 |
| `backup.dir` | str | `""` | 路径 | 备份目录；留空 = 当前库所在目录下 `backups/`；可填外部绝对路径 |
| `backup.alert_cooldown_minutes` | int | 30 | 1–1440 | 备份失败告警冷却（分钟）；复用 `NotificationService`，去重键 `db_backup:fail` |

**备份语义**：用 `sqlite3.Connection.backup()` 在线逐页复制（WAL 安全、不阻塞写，不用 `shutil.copy` 直拷在写库文件）；文件名 `app-YYYYMMDD-HHMMSSZ.db`（UTC，避免本地时区歧义）；先写临时名再原子 `os.replace`，失败不破坏既有旧备份；写完即校验 `PRAGMA integrity_check` 必须 `ok` 并读取 `schema_migrations` 迁移数与 `user_version`；校验失败只删临时文件、不更新「最近成功」、发失败告警。双重轮转：`keep_days` 过期删除 + 数量上限 `max(keep_days*2, 14)`；只删自身命名规则的文件，目录内其他文件不动。调度复用既有 5s `_device_jobs_loop`（不新起线程/ task）；状态持久化在 settings `backup.state`。

### 系统与事件

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/system/stats` | 全局速率、累计上传、任务计数、磁盘剩余、监听端口与连接状态、IP 发布状态 |
| GET / PUT | `/api/settings` | 读取/更新可热生效设置：`bt.global_download_limit`/`bt.global_upload_limit`（立即应用到 libtorrent）、`bt.min_free_space_gb`、`bt.seed_after_download`、`bt.max_active_downloads`、`bt.max_active_seeds`（修改后立即按槽位暂停/恢复下载/做种任务，超出部分自动排队）、`bt.slow_skip_hours`、`bt.seed_ratio_limit`、`bt.seed_time_limit_hours`、`bt.auto_public_trackers`、`bt.extra_trackers`（公共 tracker 列表：scheme 白名单 `http/https/udp/ws/wss`、最多 20 个、按去重键去重；更新后即时应用到现有任务句柄）、`catalog.sync_interval_hours`、`share.default_expire_days`、`share.global_download_limit`、`share.max_concurrent_downloads`、`publish.keep_releases`、`alert.enabled`、`alert.cooldown_minutes`、通知与自动化键（见下「设备活动事件与通知自动化」）；返回 `{"settings":{...}}`，未知键/类型越界 400 |
| GET | `/healthz` | 存活与引擎就绪（公开，仅返回最小信息） |
| WS | `/api/ws` | 已实现：须经 Hub 网关签名头鉴权（未授权关闭 1008）；每 1 秒推送 `{type:"snapshot",ts,system,tasks,catalog:{meta,sources}}`；经 Hub 网关 WebSocket 升级与隧道承载 |

WebSocket 消息示例：

```json
{
  "type": "snapshot",
  "ts": 1766030000,
  "system": {"dl_rate": 0, "ul_rate": 1048576, "free_space": 123456789000},
  "tasks": [
    {"id": 3, "state": "seeding", "progress": 1.0, "dl_rate": 0, "ul_rate": 524288,
     "uploaded": 21474836480, "ratio": 1.42, "num_peers": 5, "num_seeds": 2}
  ]
}
```

### 静态资源与前端路由

- `/` 及前端路由（`/games`、`/library`、`/tasks`、`/shares`、`/sources`、`/publish`、`/settings`）返回 SPA 入口。**匿名访客（2026-12-19 r27）**：`/`、`/games` 经网关公开放行，前端以 `/api/me` 401 判定访客态——仅显示「游戏目录」与「登录」按钮，目录页隐藏「加入任务/刷新榜单/已入库筛选」，保留浏览、搜索、合集、详情、收藏与复制磁力；访问 `/tasks` 等管理页仍被网关 302 到 Hub 登录（登录后回跳 `/tasks`），路由守卫在直连 18080 场景下将访客重定向到 `/games`。公开分享页 `/s/{token}` 同样需要加载 SPA 入口与 `/assets/*`，匿名访问必须放行（清债 D1b）。
- `/assets/*` 构建产物带 `Cache-Control: public, max-age=31536000, immutable` 长缓存头，对匿名只读公开（仅静态 JS/CSS/字体/图片，无敏感数据）；已由 Service 托管（GET/HEAD；HEAD 返回 `Content-Length` 与长缓存头无响应体；路径穿越拒绝）。
- `/api/*`、`/catalog/*`、`/c/*`、`/s/*` 优先匹配，未命中返回 404 JSON，避免 SPA 兜底；SPA 路由 `/games`、`/library`、`/tasks`、`/shares`、`/sources`、`/publish`、`/settings`、`/audit` 返回构建的 `index.html`（`/` 在无前端构建产物时回退 M1 最小页）。
- 目录浏览页使用 `/games`，`/catalog/*` 留给对外目录源。

## 四、网关与中转流量控制接口

- Hub 配置项（配置文件/环境变量，非 Service API）：`bt_relay.enabled`（**实验项，默认 `false`**；16881 已从默认 compose/1a/1c 移除，仅保留默认关闭的实验开关，不属 Phase 1 验收）、`bt_relay.public_port=16881`、`bt_relay.max_kbps=1024`、`bt_relay.monthly_budget_gb=100`、`bt_relay.port`（指向目标 Service 6881）。2026-12-19 审查结论：该中转缺少对等发现机制且固定单端口，无法作为 IPv4-only 用户的入站兜底；IPv4-only 用户接受仅出站做种。
- 网关文件代理：默认关闭（大文件只走节点 IPv6 直连）；开启时按 Service/令牌桶限速并计费统计。IPv4-only 用户无 HTTP 分享兜底。
- 分享直连限速：IPv6 直连流量不经过 Hub，需在 Service `share.global_download_limit` / 单令牌限速自行控制；Hub 仅统计上报的流量。

## 五、运维增强接口（2026-12-19 r25/r26）

- `POST /api/tasks` 新增可选字段：`priority`（0/1/2 或 low/normal/high）、`variant_id`（与 `game_id` 搭配，选择复古 schema v2 变体）、`selected_file`（种子内相对路径，用于 romset 单文件下载）；`PATCH /api/tasks/{id}` 新增 `priority` 与 `selected_file`（种子内相对路径，可改选合集内其他文件，如更新补丁 NSZ；空值清空，合法持久化并复位 `selection_applied`）。任务对象新增 `priority`、`auto_paused_reason`（`seed_slot` / `seed_lifecycle` / `low_space` / `slow_metadata` / `download_slot`）、`selected_file`、`selection_applied`、`seeding_since`。
- 系统与告警：`GET /api/system/stats` 增加 `min_free_space_gb`、`low_space`；`GET /api/system/alerts?limit=` 返回开关、Webhook 是否配置（不返回 URL）、活跃告警与最近事件；`POST /api/system/alerts/check` 立即评估并发送；`GET /api/system/media-health` 返回图片代理缓存与各主机冷却状态。
- 发布版本化：`GET /api/publish/releases?lang=&limit=` 返回版本列表（`added_count`/`updated_count`/`deleted_count`、`active` 标记）；`POST /api/publish/releases/{release_id}/rollback` 回滚并返回最新发布状态。
- 新增可热生效设置：`bt.slow_skip_hours`、`bt.seed_ratio_limit`、`bt.seed_time_limit_hours`、`publish.keep_releases`、`alert.enabled`、`alert.cooldown_minutes`。
- `/healthz` 新增 `build: { ref, commit, time }`（来自镜像构建参数 `BUILD_REF`/`BUILD_COMMIT`/`BUILD_TIME`）。

## 六、自建游戏库接口（S7，2026-12-20）

管理端「发布游戏」页（`/library`，需登录）用于上传游戏文件/文件夹或指定 `data/` 下已有本地文件夹，后台制种生成 `.torrent` 与磁力链并以 `seed_mode` 开始做种，同时写入游戏目录（自建游戏，可编辑详情/封面/截图）。所有 `/api/library/*` 需登录（gateway 模式下需完整 query 参与签名）。

- 路径浏览与检查：`GET /api/library/browse?path=data` 列出数据卷目录（隐藏 `data/library/media` 与点文件）；`GET /api/library/inspect?path=data/...` 返回来源统计（文件数/大小/保存路径/预览）。
- 分片上传：`POST /api/library/uploads`（`filename`、`relative_path`、`folder`、`total_size`）创建会话 → `PUT /api/library/uploads/{id}/chunk?offset=N`（原始字节，单分片 ≤16 MiB，偏移不连续返回 409 `TSB_UPLOAD_OFFSET`）→ `POST /api/library/uploads/{id}/complete` 原子移动到 `data/library/<folder>/<rel_path>`；`DELETE /api/library/uploads/{id}` 取消并清理（须 `confirmed=true`，缺/假 400 `TSB_CONFIRM_REQUIRED`）；`GET /api/library/uploads` 列出未完成会话。不自动解压压缩包，磁盘不足按 `bt.min_free_space_gb` 返回 507。
- 制种与做种：`POST /api/library/publish`（`path` 必填，可为 `data/...` 目录/文件或上传完成后的 `data/library/<folder>`；`game_id` 复用已有自建游戏，或用 `game` 创建新自建游戏，`title` 缺省取来源目录名）→ 202 `{job_id, ...}`。后台任务 `GET /api/library/jobs/{id}` 返回 `status`（`running`/`done`/`error`）、`stage`、`progress`（0–100）、`error`、`result`。成功后 `result` 含 `game_id`、`game`、`task`、`duplicate_task`、`btih`、`magnet`、`torrent_url`（`/t/<btih>.torrent`）、`name`、`size_text`、`size_bytes`、`file_count`、`piece_length`、`piece_count`、`path`、`publish`。`.torrent` 存 `state/torrents/<btih>.torrent`；任务 `notes=library:<root_name>`、`save_path` 为游戏目录父目录，以 `seed_mode` 直接做种；下载队列仲裁排除 `library:%`。删除此类任务且 `delete_data=true` 时只删除 `save_dir/root_name`，不影响同父目录其他游戏。
- 自建游戏管理：`GET /api/library/games`（`{items, total}`）、`POST /api/library/games`（`title` 必填，可选 `magnet`/`description`/`developer`/`publisher`/`genre`/`year`/`interface_lang`/`voice_lang`/`multiplayer`/`version`/`titles`/`cover`/`screenshots`）→ 201；`GET/PUT/DELETE /api/library/games/{id}`（PUT 为部分更新合并；DELETE 须 `confirmed=true`，缺/假 400 `TSB_CONFIRM_REQUIRED`）。游戏视图在既有字段基础上增加 `is_custom`、`btih`、`has_task`、`task_state`、`publishable` 等。
- 封面与截图：`POST /api/library/games/{id}/images?kind=cover|screenshot`（原始图片字节，≤12 MB，Pillow 统一转 WebP 存 `data/library/media/<uuid>.webp`，截图最多 24 张）返回更新后的游戏与 `uploaded_image`；`DELETE /api/library/games/{id}/images?url=...`（删除封面时加 `kind=cover`；须 `confirmed=true`，缺/假 400 `TSB_CONFIRM_REQUIRED`）。PUT `screenshots` 数组可重排或把截图设为封面。DB 中保存相对 URL `/media/custom/<file>`。
- 公开资源（无需鉴权，不在 `/api` 下）：`GET/HEAD /media/custom/{filename}` 提供自建游戏媒体；`GET/HEAD /t/{btih}.torrent` 提供种子文件下载。**adep 网关部署时需把这两个前缀加入匿名只读白名单**；目录导出时 `cover`/`screenshots` 的相对地址自动改写为 `public_base_url` 绝对地址。
- 上游兼容：自建游戏归属隐藏源（`catalog_sources.url='custom://library'`、`hidden=1`），上游同步/聚合只重建 `is_custom=0` 行并保留自建游戏，`item_count` 含自建数量；隐藏源不出现在上游源列表与告警中。手动创建且无磁力的自建游戏在目录可见但 `publishable=false`，不会导出到发布目录。
- 错误码：`TSB_LIBRARY_PATH_INVALID`(400)、`TSB_LIBRARY_EMPTY`(400)、`TSB_LIBRARY_UPLOAD_INVALID`(400)、`TSB_UPLOAD_NOT_FOUND`(404)、`TSB_UPLOAD_NOT_ACTIVE`(409)、`TSB_UPLOAD_OFFSET`(409)、`TSB_UPLOAD_OVERFLOW`(413)、`TSB_UPLOAD_CORRUPT`(400)、`TSB_UPLOAD_INCOMPLETE`(409)、`TSB_UPLOAD_TOO_LARGE`(413)、`TSB_LIBRARY_MEDIA_INVALID`(400)、`TSB_LIBRARY_MEDIA_TOO_LARGE`(413)、`TSB_LIBRARY_MEDIA_LIMIT`(400)、`TSB_CUSTOM_GAME_NOT_FOUND`(404)、`TSB_LIBRARY_JOB_NOT_FOUND`(404)、`TSB_TORRENT_NOT_FOUND`(404)。


## 七、操作审计接口（2026-12-21）

- 统一入账：网关/独立两种模式的所有 `/api/*` 写方法（POST/PUT/PATCH/DELETE）由审计中间件记录，包含成功写操作与 401/403 拒绝；不保存请求体（避免令牌/密码/分享口令入库），`PUT /api/library/uploads/{id}/chunk` 分片上传跳过。`POST /api/auth/login`、`POST /api/auth/logout` 也记入（动作 `auth.login` / `auth.logout`）。
- 查询：`GET /api/audit-logs?limit=100&action=&result=&actor=`（需登录，只读账号可查看）。`limit` 1–200（非法 400）；`action` 精确匹配动作键；`result` 为 `ok` / `denied` / `error`；`actor` 按操作人邮箱模糊匹配。返回：
  ```json
  {
    "items": [
      {
        "id": 12,
        "created_at": 1766290000,
        "actor_email": "ops@example.com",
        "actor_user_id": "user-1",
        "actor_role": "readonly",
        "action": "settings.update",
        "action_label": "修改系统设置",
        "method": "PUT",
        "path": "/api/settings",
        "target": "",
        "status_code": 403,
        "result": "denied",
        "detail": "PUT /api/settings"
      }
    ],
    "total": 1,
    "limit": 100,
    "actions": [{"value": "settings.update", "label": "修改系统设置"}]
  }
  ```
- 动作键（主要）：`auth.login`、`auth.logout`、`settings.update`、`publish.settings`、`publish.rebuild`、`publish.token.rotate`、`publish.rollback`、`task.create/import/import_batch/update/pause/resume/recheck/delete`、`share.create/revoke`、`source.create/update/delete/test/sync`、`catalog.sync`、`collections.refresh`、`library.upload.start/complete/cancel`、`library.game.create/update/delete/image.add/image.remove`、`library.publish`、`alerts.check`，未登记接口兜底 `api.write`。
- 前端：`/audit`「操作日志」页（导航「操作日志」）支持按操作类型 / 结果 / 操作人邮箱筛选，展示时间、操作人、角色、操作、对象与状态码；只读账号同样可查看。`/settings`、`/publish`、`/sources`、`/library` 统一使用 `ReadonlyBanner` 组件提示只读；`web/src/permission.js` 集中 `canWrite` 状态，`api.js` 在请求层对只读账号的非会话写请求（除登录/退出）直接拦截，作为新页面默认兜底；`web/e2e/readonly-audit.mjs`（`bun run e2e:readonly`）对只读/管理员的全部配置页做控件级回归。


## 设备远程控制与磁力推送（B7，2026-12-22）

- `POST /api/devices/{device_id}/dispatch`：`{action, title_id?, title?, nsp_url?, params?, confirmed?}`，`action` 白名单见 `012_device_remote_actions.sql` / `014_device_app_exit.sql`；`reboot/shutdown/app_uninstall/app_exit/fs_delete/fs_move` 须 `confirmed=true`；受保护路径缺确认 400 `TSB_CONFIRM_REQUIRED`。
- `GET /api/devices/{device_id}/apps`（admin/只读）：取最近一次 `app_list` 回传并按目录库 `games.title_id`（大小写不敏感）关联，返回 `{device_id, updated_at, items:[{title_id, version, storage, type, type_label, matched, name, cover, catalog_version, size_bytes}]}`；未命中 `matched=false`、`name/cover` 为空、`size_bytes=null`，保留 TitleID 不伪造信息；设备不存在 404 `TSB_DEVICE_NOT_FOUND`。
- `POST /api/devices/{device_id}/magnet`（admin）：`{game_id?, variant_id?, magnet?, title?, title_id?}` → `{job, torrent_task, duplicate}`；平台下载完成后自动下发 install。
- `GET /api/device-download-jobs?device_id=`（admin）：`{items:[job]}`，job 含 `state=downloading|converting|dispatching|dispatched|done|failed`、`progress`、`file_name`、`error`，以及 NSZ 转换字段 `source_format/converted_format/convert_state/convert_error/convert_mode/convert_progress/convert_bytes/convert_total/convert_started_at/convert_eta_sec/source_sha256/product_sha256/product_path`（迁移 020/021/022 落地）；`POST /api/device-download-jobs/{job_id}/retry` 重试转换失败任务。
- `GET /api/device-downloads/{ticket}`（公开读）：按 1 h TTL 随机票据下发 NSP 文件，支持 `Range` 206；票据形状 16–128 位 `[A-Za-z0-9_-]`，Hub 网关只放行 GET/HEAD。（D22 加固：`device_download_tickets.ticket_hash` 与 `device_download_jobs.ticket_hash` 仅存 SHA-256 哈希，明文票据不再落库。D24 收紧：票据绑定 `device_id` + `device_task_id`，跨设备/跨任务 403 `TSB_DOWNLOAD_TICKET_FORBIDDEN`；任一终态（done/failed/超时清理/取消）立即删哈希吊销并把任务行 `nsp_url`/`command` 脱敏为 `<redacted>`；过期由巡检清理；有效期内允许重复 GET/Range 续传。）
- 设备端任务：`GET /api/devices/me/tasks` 返回项新增 `params` 与 `command`（sysmodule 8099 文本命令）；`POST /api/devices/me/tasks/{id}/report` 回传多行 `result_msg`（v47/r92 起上限 65536 字符；旧版 12000 字符）与结构化 `detail`（上限 60000 字符）。
