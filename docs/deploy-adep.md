# 部署到 adep 平台

TorrentSeedBox 可以在不修改代码的前提下部署到 adep 平台：由 adep Hub 提供统一登录与网关，Hub 网关把已登录用户身份以 HMAC 签名头（`X-Adep-*`）注入 Service，Service 在 `gateway` 鉴权模式下校验签名并识别用户。独立部署（`standalone` 模式）与 adep 部署共用同一份业务代码与镜像，差异只在鉴权模式与入口配置。

## 1. 构建镜像

使用仓库内的 `service/Dockerfile`，构建上下文为 `service/`：

```bash
docker build \
  --build-arg BUILD_REF="$(git rev-parse --short HEAD)" \
  --build-arg BUILD_COMMIT="$(git rev-parse HEAD)" \
  --build-arg BUILD_TIME="$(date -Iseconds)" \
  -t adep/torrentseedbox:latest ./service
```

国内网络可追加 `--build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple --build-arg NPM_REGISTRY=https://registry.npmmirror.com`。

镜像内包含后端代码与前端构建产物，以非 root 用户 `10001:10001` 运行，监听 `8080`（HTTP）与 `6881`（BitTorrent TCP/UDP）。

## 2. Service 声明

一个可直接参考的声明示例见 [deploy/adep/service.example.json](../deploy/adep/service.example.json)。关键字段：

| 字段 | 建议值 | 说明 |
| --- | --- | --- |
| `image` | `adep/torrentseedbox:<tag>` | 上一步构建的镜像 |
| `ports` | `http`：`8080/http/hub_http`；`direct`：`8080/http/ipv6_direct/publicPort=18080` | Hub 域名入口用于管理端与公开页面；IPv6 直连端口用于大文件直接访问 |
| `volumes` | `torrentseedbox-data -> /var/lib/torrentseedbox` | 持久化数据根（SQLite、下载与做种数据、fastresume、导出目录） |
| `resources` | `cpu: 1`, `memoryMb: 1024` | 同步目录后常驻内存约 40–130 MiB，按目录规模调整 |
| `healthcheck` | `httpGet: /healthz`, `intervalSec: 5` | 存活检查，无需鉴权 |
| `env` | `TSB_AUTH_MODE=gateway`、`TSB_PUBLIC_BASE_URL=https://<你的盒子域名>`；可选 `TSB_ADMIN_EMAILS=<逗号分隔管理员邮箱>`、`TSB_AUTH_HUB_URL=https://<Hub 域名>` | 外部地址用于分享链接与目录发布；白名单外的已登录账号只读（默认仅 `adep@foxmail.com` 可写）；Hub 地址用于「退出登录 / 切换账号」调用 Hub 登出接口，未配置时按 `box.<域名>` 自动推导为 `https://<域名>` |
| `secretRefs` | `["ADEP_GATEWAY_SECRET"]` | 由 adep Agent 注入网关共享密钥；**不要把密钥写进 `env`** |
| `placement` | 如 `labels: ["arch=amd64"]` | 按节点架构调度 |

## 3. 网关密钥

- 在 adep Hub 侧配置 `BOX_GATEWAY_SECRET`，在 Agent 侧配置同值的 `ADEP_GATEWAY_SECRET`（支持通过密钥文件注入）。
- Service 声明中只写 `secretRefs: ["ADEP_GATEWAY_SECRET"]`；Agent 仅在声明包含该引用时把密钥注入容器环境变量。
- Service 校验 Hub 注入的身份头：`X-Adep-User-Id`、`X-Adep-Ts`、`X-Adep-Signature`（签名口径 `HMAC-SHA256(secret, METHOD + "\n" + PATH + "\n" + user_id + "\n" + ts)`，时间窗默认 ±60 秒，可用 `TSB_GATEWAY_MAX_SKEW_SEC` 调整）。
- 密钥缺失或为空时，Service 在 `create_app()` 阶段 fail loud，进程退出非 0，不会在无鉴权状态下接受请求。

## 4. Hub 网关与反向代理要点

- `box.<域名>` 路由到 Hub 网关，由 Hub 对非公开路径做登录校验（未登录的页面请求 302 到 Hub 登录页，登录后回跳 `/tasks`）。
- 公开路由免登录：`/healthz`、`/s/*`（分享页与下载）、`/catalog/*`、`/c/*`、`/assets/*`，以及公开只读目录 API（`/api/catalog/games*`、`/api/catalog/collections`、`/api/media/image`）。
- WebSocket `/api/ws` 需要透传 `Upgrade` / `Connection` 头。
- 保留 `Range`、`ETag`、`If-None-Match` 头；不要缓存 `/api/*`；不要在代理层对目录 JSON 强制 gzip（大响应建议直接走 IPv6 直连或独立带宽入口）。
- 反向代理需透传 `X-Forwarded-Proto`，以便独立模式（如使用）正确设置 `Secure` Cookie。

在 adep 模式下 **不需要** 配置 `TSB_ADMIN_PASSWORD`：`/api/auth/login` 不提供密码登录；`/api/auth/logout` 仅用于退出/切换账号，由 Service 服务端调用 Hub `POST /api/auth/sign-out` 结束 Hub 会话后整页跳回 Hub 登录页（`redirect_url` 为 IdP 登出地址或 Hub `/login?callbackURL=...`）。Hub 基址默认由 `TSB_PUBLIC_BASE_URL` 的 `box.<域名>` 推导为 `https://<域名>`，特殊域名可用 `TSB_AUTH_HUB_URL` 覆盖。若同时检测到 `ADEP_GATEWAY_SECRET`，`TSB_AUTH_MODE=auto`（默认）会自动走 `gateway` 模式；建议仍显式写明 `TSB_AUTH_MODE=gateway` 避免误配置。

## 5. 与独立部署的差异

| 项目 | 独立部署（standalone） | adep 平台（gateway） |
| --- | --- | --- |
| 登录方式 | 管理员密码 + `tsb_session` Cookie（`POST /api/auth/login`） | Hub 登录，网关注入 `X-Adep-*` 签名头 |
| 退出登录 / 切换账号 | 清 `tsb_session` Cookie 后回 `/login`（`/api/auth/logout`） | Service 服务端调用 Hub `POST <hub>/api/auth/sign-out` 结束 Hub 会话，回传清除 Cookie 并整页跳 Hub 登录页（IdP 账号先走 IdP 登出）；只读账号同样可退出 |
| 管理端鉴权 | 内置 | 网关 + Service 校验共享密钥 |
| WebSocket 鉴权 | 会话 Cookie | 网关签名（透传 `X-Adep-*` 头） |
| 分享访问密码 Cookie 签名密钥 | 会话密钥（`config/session_secret` 或 `TSB_SESSION_SECRET`） | 网关共享密钥（保持旧数据兼容） |
| 直连地址头 | 忽略 | 兼容 `X-Adep-Direct-Base` 短签名（分享页链接已改为相对路径，不再依赖） |
| 部署入口 | `docker compose up -d --build` | adep Hub / Agent |

两种模式仅影响鉴权层，任务、分享、目录同步/发布、设置等业务行为完全一致。