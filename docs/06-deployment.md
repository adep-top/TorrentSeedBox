# 06 部署与安全（v2）

## 默认部署基线

| 项目 | 基线 |
| --- | --- |
| Hub | 阿里云现有 adep 实例（`/opt/adep/docker-compose.yml`，容器 `adep-app`，`127.0.0.1:3000`）上扩展；**复用 1Panel OpenResty 的 80/443**，不另起 Caddy；只存元数据，不存游戏数据 |
| 数据面 | 家里 NAS 上 Docker Compose 运行 `adep-agent`（容器）+ 可选的 `docker-socket-proxy`；Agent 托管 TorrentSeedBox Service 容器（x86_64/amd64） |
| 数据根 | NAS 宿主机 `/vol1/adep/`（可配；当前实测可用约 395 GB），挂载到 Agent 容器 `/adep`；Service Volume 映射到容器 `/var/lib/torrentseedbox` |
| 公网入口 | `https://adep.top`（控制台，已代理 `127.0.0.1:3000`）与 `https://box.adep.top`（TorrentSeedBox）由现有 OpenResty 提供 TLS；安全组 80/443 已放行；`16881/tcp` 历史已放行并实测可达，但 BT 中转已降级为**默认关闭的实验项**（不在默认 compose 中监听，仅保留开关）；两张通配证书均已于 2026-12-18 续期成功（`*.jajabjbj.top` 18:02、`adep.top`/`*.adep.top` 18:34），有效期至 **2027-03-18** 并外部验证；**服务域名定为 `https://box.adep.top`**（已解析到 Hub，由 `*.adep.top` 覆盖；`box.jajabjbj.top` 现解析到家庭 IPv4，不可用，需删除或改指向 Hub） |
| BT | IPv6 直连为主（Phase 0 已通过，默认 `ipv6_direct=true`；**路由器动态 IPv6 放行已安装**；Agent 心跳周期采集默认路由接口全局 IPv6 上报已实现，节点 IPv6 变化记 `ipv6_changed` 事件）；阿里云固定 TCP 中转降级为**默认关闭的实验项**（`16881/tcp`、`max_kbps=1024`、`monthly_budget_gb=100`，不属 Phase 1 验收）；UDP 中转 Phase 2；**IPv4-only 用户接受仅出站做种**（无 HTTP 分享兜底、无 BT 入站兜底） |
| 管理登录 | 统一走 Hub 登录（OIDC/管理员白名单）；Service 无独立管理员密码，校验 Hub 网关签名头（Phase 1a 共享密钥 `BOX_GATEWAY_SECRET` = `ADEP_GATEWAY_SECRET`）。网关模式下仅白名单邮箱可写，默认 `adep@foxmail.com`，其余已登录账号只读；白名单可用 `TSB_ADMIN_EMAILS`（逗号分隔）覆盖，详见 `docs/05-api-design.md`「管理员白名单与只读账号」。退出登录/切换账号由前端账号菜单触发 `POST /api/auth/logout`，Service 带 Hub 会话 Cookie 服务端调用 Hub `/api/auth/sign-out` 并回跳 Hub 登录页（Hub 地址默认由 `box.<域>` 推导，可用 `TSB_AUTH_HUB_URL` 覆盖） |
| 操作审计 | 所有 `/api/*` 写操作（含只读账号被拒）自动记录到 SQLite `audit_logs`（迁移 `009_audit_logs.sql`，启动自动应用），页面 `/audit` 可查；不保存请求体，无需额外环境变量 |
| 通知 Webhook | 事件推送（安装完成/失败、设备上下线、传输完成、截图失败等）的飞书机器人地址只走环境变量 `TSB_FEISHU_WEBHOOK` 或数据根 `config/config.toml` 的 `[alert].feishu_webhook`；**不入库、界面不回显完整地址、不写入日志/仓库/文档**，接口仅回显 `webhook_configured` 布尔；未配置时事件标记 `unconfigured` 不外发。申请方式：飞书群 → 设置 → 群机器人 → 添加自定义机器人，复制 Webhook 填入部署环境变量 |
| 设备端部署文件 | `/devices` 页的 sysmodule / bridge / 安装脚本下载来自 `TSB_DEVICE_ASSETS_DIR`（默认仓库 `device-agent/dist`，compose 只读挂载 `./device-agent/dist:/app/device-assets:ro`）；产物用 `tools/package_device_assets.sh` 生成，目录缺失时页面仅显示提示，不影响添加设备/复制配置 |
| 内网 8099 部署 sysmodule | `python3 tools/switch_ctl.py deploy device-agent/dist/tseed-sysmodule.nsp`：先上传并校验暂存文件，`CPY` 到 `exefs.nsp.new`，通过后把旧版 `MV` 为 `exefs.old.nsp`、新版 `MV` 为 `exefs.nsp` 并校验，最后发重启命令；规避直接覆盖运行中 `exefs.nsp` 返回 `0xd401`，旧版保留供回滚；命令失败自动重试，恢复后立刻 `PING` 确认版本 |
| 设备端 TLS CA bundle | sysmodule v38 默认 `tls_verify=auto`：仅当 SD 上存在 CA bundle（默认路径 `/switch/agent/ca-bundle.crt`，PEM）才开启证书校验；bundle 可由 8099 文件管理/`switch_ctl.py put` 推到该路径，无需重发 NSO。`remote.conf` 可显式 `tls_verify=on|off` 或 `ca_bundle_path=...`；设备 RTC 时间偏差会导致证书有效期校验失败。bundle 不随 NSO 打包，轮换根 CA 时只更新 SD 文件 |
| 镜像构建 | Agent 容器内 docker CLI + buildx，经宿主机 Docker 通道构建 Service 镜像并 `--load` 到本机（Phase 0 实测 0.85 s）；**构建上下文由 adep CLI/脚本打包成 tar 提交到 Hub 构建 API**，不依赖 Hub 拉取源码；**D9 已实测（2026-12-19）：NAS 基础镜像 `python:3.11-slim-bookworm` + 清华 pip（libtorrent 2.1.3 轮子 2–4s 可装可 import）+ npmmirror + `oven/bun:1.3.14-alpine` 前端 builder，两阶段 buildx 构建 16s 成功，不需预构建基础镜像兜底** |
| 磁盘保护 | Volume 剩余低于 `50 GB` 暂停新任务并提示，不自动删数据 |
| 开发机 | Mac mini（arm64）仅用于开发、单测与 Phase 0 测试；不再作为生产主节点 |
| Hub 资源约束 | 阿里云 2 vCPU / 1870 MiB RAM，available 约 656 MiB（现有 `adep-app` RSS ~302 MiB、17 个容器含 8 个空闲 `adep-pool` 约 100 MiB），根盘可用约 9.2 GB；扩展须复用现有进程与 OpenResty，不新增独立 DB/Caddy 容器；详见 `11-phase0-validation.md` |

> 原 v1 的「Mac mini Docker Compose 单机 + 局域网优先」基线已作废，见 `docs/10-review-and-decisions.md`。Phase 0（2026-12-18）结论为「调整后 Go」，实测数据与约束见 `docs/11-phase0-validation.md`。

## 部署拓扑与前置条件

1. **阿里云**：安全组放行 22（限制来源）、80、443（已实测可连）；`16881/tcp` 历史已放行并实测可达（2026-12-18 用临时监听 + Mac 连接验证，测后已清理），但 2026-12-19 审查后降级为**实验项、默认关闭**，正式部署不监听该端口，仅在显式开启实验开关时按需放行/监听。available 内存约 656 MiB、根盘可用 9.2 GB（建议保留近 2–3 个回滚 tag）；**复用现有 `/opt/adep` 的 adep 部署与 1Panel OpenResty**，不新增 Caddy/独立数据库容器。实例规格 `ecs.e-c1m1.large`（2C2G），**公网带宽 3 Mbps /「按固定带宽」（不限流量、无按 GB 计费，但 3 Mbps 是硬上限）**；域名 A 记录指向 `203.0.113.10`；证书由 1Panel 管理：原 `*.jajabjbj.top` 已过期，2026-12-18 修复 `website_ssls` id=4 SAN 冗余后于 18:02 自动续期成功（有效至 2027-03-18，`adepdoc.jajabjbj.top` 外部验证新证书）；`adep.top`/`*.adep.top`（原 2026-12-25 到期）在补 Cloudflare 账号授权后于同日 18:34 重新签发成功（至 2027-03-18，`adep.top`、`test.adep.top` 外部验证）；详见 `11-phase0-validation.md` §十。
2. **NAS**：实测 x86_64（amd64）、Debian 12、32 核、124 GiB RAM；Docker 28.5.2、buildx 0.29.1、cgroup v2、overlay2（data-root `/vol1/docker`）；`/vol1` 可用约 395 GB（80% used），低于长期建议的 500 GB；`/vol02` 为 CIFS 网络盘（可用约 5 TB，不作为默认数据根）。建议剩余空间 ≥ 50 GB 再启动新任务；长期扩容可加本地盘。
3. **路由/宽带**：OpenWrt 24.10.5，LAN IPv6 前缀 `2001:db8:6ce9:8200::/60`（租期约 2.8 天，会变化）；NAS `eth0` 地址动态续租（实测 preferred_lft 约 4 分钟）；路由器 `forward` 默认 drop，原有 `kf_all` 静态规则指向过期地址。**已安装动态放行**（2026-12-18）：fw4 named set `tsb_nas6` + 规则 `TSB-NAS-HTTP-18080` / `TSB-NAS-BT-TCP-6881` / `TSB-NAS-BT-UDP-6881`（仅 WAN→LAN IPv6），由 `/usr/sbin/tsb-nas6-sync` 维护——从 NDP 邻居表按 NAS 网卡 MAC（`02:00:5e:10:00:01`、`02:00:5e:10:00:02`）、odhcpd 租约主机名 `NAS-01` 及可选 `/etc/tsb-nas6-hints` 收集当前全局地址并更新 set；cron 每分钟执行，`/etc/init.d/tsb-nas6`（S99）在启动时填充。已实测外部 TCPLab：`18080/tcp` open、`6881/tcp` open、对照 `18081/tcp` closed；`firewall reload` 保留 set，`firewall restart` 后脚本可重建；整机重启未做实测。
4. **出网与上游**：NAS 需能访问 Hub 443（实测 WSS/HTTPS 正常）；GitHub raw 及常见免费镜像实测不可用或极慢（约 3–21 KB/s 或超时/403）。已在自建 Gitea 发布 `zh_hans` 目录镜像 `a/switch-game-collection`（`https://git.a.jajabjbj.top:6602`）：主源 `https://git.a.jajabjbj.top:6602/a/switch-game-collection/raw/branch/main/zh_hans/ZH_Hans_catalog.json`，增量 `.../catalog_diff.json`；NAS 实测整包 21,832,563 B 用时 0.23 s（约 95 MB/s），JSON 为 7,387 条，git blob 与上游一致。仍保留 `local_file` 与多上游能力，镜像当前仅含 `zh_hans`。
5. **Docker IPv6 发布**：实测 `-p '[::]:port:containerPort'` 仅监听 IPv6（IPv4 本地连接被拒）；需局域网 IPv4 时同时发布 `0.0.0.0` 与 `[::]`，公网直连只使用 IPv6。

## 一、阿里云 Hub 部署

### 1. 组件

- **adep Hub**：基于扩展后的 adep 源码构建镜像（`adep-hub`，也可自现有 `adep-app` 升级），复用 `/opt/adep` 的 compose 与 `/app/data` 数据卷，运行 API/控制台/节点与服务管理/隧道汇聚（Phase 1 同机进程，不拆独立 relay 进程；**不再部署 Caddy**）。
- **OpenResty（1Panel 现有）**：继续占用 80/443；`adep.<域名>` 反代至 Hub 控制台（现有 `127.0.0.1:3000` 或新 Hub 端口），`box.<域名>` 反代至 Hub gateway（同一 Hub 端口即可，由 Hub 按 Host 路由）；保留 `Range`、`ETag`、`If-None-Match`、`Upgrade` 等头，不对目录 JSON 开 gzip 或缓冲大响应。
- **BT TCP 中转（实验项，默认关闭）**：仅当显式开启实验开关时才由 Hub 固定监听 `16881/tcp`，查表转发到隧道 `tcp` 流（该流尚未实现）；不放在 80/443。默认 compose 不声明该端口、不监听。**阿里云安全组 `16881/tcp` 历史已放行并实测可达，实验启用前需确认放行策略**；2026-12-19 审查结论：该中转缺少对等发现机制且固定单端口，不能作为 IPv4-only 用户的入站兜底。
- **数据库**：复用 adep 的 SQLite（WAL），数据目录挂载卷，定期备份；不新增 PostgreSQL/Redis 容器以节省内存。

### 2. Compose 示意（在现有 `/opt/adep/docker-compose.yml` 上增量调整，落地时核对实际入口）

```yaml
services:
  adep-app:
    image: adep-hub:local            # 或升级现有 git.a.jajabjbj.top:6602/a/adep:latest
    environment:
      - ADEP_PUBLIC_URL=https://adep.example.com
      - ADEP_SERVICE_BASE_URL=https://box.example.com
      - BOX_GATEWAY_SERVICE=<projectRef>/torrentseedbox   # box.<域名> 绑定到该 Service
      - BOX_GATEWAY_SECRET_FILE=/run/secrets/box_gateway_secret   # 与 Agent 的 ADEP_GATEWAY_SECRET 同值；缺失 fail loud
      # 实验项：BT TCP 中转默认关闭，不在默认 compose 中监听 16881
      # - ADEP_BT_RELAY_ENABLED=true
      # - ADEP_BT_RELAY_PORT=16881
      # - ADEP_BT_RELAY_MAX_KBPS=1024
      # - ADEP_BT_RELAY_MONTHLY_BUDGET_GB=100
    secrets:
      - box_gateway_secret
    volumes:
      - /opt/adep/hub/data:/app/data   # 实际沿用现有 adep_app-data 卷
      - /opt/adep/hub/config:/app/config
    ports:
      - "127.0.0.1:3000:3000"          # 仅本机监听，由 1Panel OpenResty 反代
      # - "16881:16881"                # 仅实验启用时取消注释（安全组需放行）
    restart: unless-stopped

secrets:
  box_gateway_secret:
    file: /opt/adep/secrets/box_gateway_secret   # 权限 600，不入仓库；与 NAS Agent 的 ADEP_GATEWAY_SECRET 同值
```

> 不要新增占用 80/443 的 Caddy/nginx 容器：主机 80/443 已由 1Panel OpenResty 占用，且阿里云可用内存约 656 MiB。现有 adep 部署已挂载 `/var/run/docker.sock`，扩展 Hub 时保持最小权限与内存预算；若扩展后 OOM，优先清理 Docker 无用镜像或停掉空闲的 `adep-pool` 容器，仍不足再升配。
>
> **网关共享密钥（清债 D1）**：Phase 1a 用 `BOX_GATEWAY_SECRET`（Hub）与 `ADEP_GATEWAY_SECRET`（Agent，注入到 Service 容器）同一值；支持环境变量或 secret 文件（`BOX_GATEWAY_SECRET_FILE` / `ADEP_GATEWAY_SECRET_FILE`）。Hub 已配置 `BOX_GATEWAY_SERVICE` 但缺密钥或密钥短于 16 字符时配置校验 fail loud（运行时缺密钥返回 503 `BOX_GATEWAY_SECRET_MISSING`）；Agent 配置了 secret 文件但不可读/为空时启动 fail loud，Service 声明 `secretRefs: ["ADEP_GATEWAY_SECRET"]` 而 Agent 未配置密钥时该 Service 对账失败并记错误（不创建容器）。不按 Service 生成/轮换（Phase 2），密钥不进日志/仓库/文档。

OpenResty 路由示意（在 1Panel 站点配置中新增/复用 vhost；`box.adep.top` 使用 `adep.top` 证书（ssl id=3，覆盖 `*.adep.top`）；`adep.jajabjbj.top` 已作为旧域下线，活动 conf 缺失属预期，如需保留旧域须单独加 301）：

> **2026-12-19 S1 联调确认**：现网 `/opt/1panel/www/conf.d/adep.top.conf` 的 `server_name adep.top *.adep.top` + `proxy/adep.conf` 的 `location ^~ /`（透传 `Host` 到 `127.0.0.1:3000`）已覆盖 `box.adep.top` 与 `*.adep.top` 证书；Hub 按 Host 分流 box 网关（`box.adep.top` 精确匹配），无需新建独立 vhost。

```text
adep.example.com {
  # 反代到 127.0.0.1:3000（Hub 控制台/API）
  # 保留 Range/ETag/If-None-Match/Upgrade；不缓存 /api/*
}
box.example.com {
  # 反代到 127.0.0.1:3000（Hub gateway 按 Host 处理登录校验、签名头注入与隧道转发）
  # 大文件分享默认不在此代理；目录 JSON 不 gzip，保留 ETag/304
}
```

- 不建议在 OpenResty 层对目录源 JSON 开 gzip；不要缓存 `/api/*`；保留 `Range`、`ETag`、`If-None-Match`、`Upgrade` 头；**`/assets/*` 必须允许匿名 GET/HEAD**（公开分享页加载 SPA 静态资源，清债 D1b）。
- 阿里云安全组务必限制 22 来源；`16881/tcp` 仅实验项启用时才监听，默认关闭；保留一键关闭能力与风控评估。
- **Phase 0 实测阿里云出方向仅约 3.6 Mbps（~0.45 MB/s）**：HTTP 大文件分享默认不走 Hub 代理，对外返回 NAS IPv6 直连 URL；Hub 只承担管理 API、分享页/元数据、目录 JSON（首次整包约 21.8 MB 约 48 s，304 命中后流量可忽略）。Phase 2 可考虑独立大带宽 relay。

### 3. 生产部署约束（清债 D3 实测，2026-12-19）

- **单进程 Hub（必须）**：节点隧道连接、流表、desired 下发与构建派发登记在 Hub 进程内；生产 `/opt/adep/.env` 原 `CLUSTER_SIZE=2` 时 HTTP 请求与 WSS 连接可能落入不同 worker，实测表现为 Service 停在 `deploying`、构建停在 `queued`（`onNodeReady` 碰巧同 worker 才偶发下发）。`/opt/adep/docker-compose.yml` 的 `environment` 必须覆盖 `CLUSTER_SIZE: "1"`（当前已加，`.env` 保持原值亦可）；adep `98281e9b` 起 `CLUSTER_SIZE>1` 且启用节点隧道时启动会打 warn。多 worker 跨进程隧道路由属 Phase 2。
- **生产变更备份/回滚**：2026-12-19 部署前备份 DB（`/opt/adep/backups/pre-p1-20261219-032738/{adep.db,adep.db-wal,adep.db-shm}`）与旧镜像 tag（`adep:rollback-pre-p1-20261219`）、compose/env 备份（`docker-compose.yml.bak-20261219-pre-cluster1`、`.env.bak-20261219-pre-cluster1`）。回滚：`cd /opt/adep && IMAGE=adep:rollback-pre-p1-20261219 docker compose up -d --wait app`（并将 compose 备份恢复）。
- **密钥配置（D1/D3）**：Hub `/opt/adep/secrets/box_gateway_secret`（600，owner 需为容器用户 `1001:1001`；已 chown 1001:1001）与 NAS `/opt/adep/secrets/gateway_secret` 同值（64 hex 字符，SHA-256 一致）；**2026-12-19 S1 联调已落地**：`/opt/adep/docker-compose.yml` 的 `app.environment` 增 `BOX_GATEWAY_SERVICE: torrentseedbox/torrentseedbox`、`BOX_GATEWAY_SECRET_FILE: /run/secrets/box_gateway_secret`，`app.secrets: [box_gateway_secret]`，顶层 `secrets.box_gateway_secret.file: /opt/adep/secrets/box_gateway_secret`（备份 `docker-compose.yml.bak-20261219-050336-pre-boxgw`、`.env.bak-20261219-050336-pre-boxgw`；`docker compose up -d --no-deps app` 重建后 healthy）。
- **TSB 生产部署事实（2026-12-19，当前镜像 `adep/torrentseedbox:r26` / Release rev 62 / desiredRevision 63，`sha256:d5fa29994376037c3aaca355210578dcf19b366035cf2ef9641a5b334831c46d`，任务优先级/慢元数据降级/低空间保护/做种生命周期/断点续传自愈、目录发布版本化回滚（首版 7,387 条已补录）、运行告警与媒体健康接口、复古目录 schema v2 与 romset 单文件选择；r24 `sha256:136f74cc3262a9e17566497c077c35efee7e23fe9b91c93298e6231c9ba93bc0` 新增受控图片代理 `cache/media`、容错搜索与详情其他版本/相关推荐，classic builder + 两阶段前端构建；r20 `sha256:31029de87a690fb3c0e66242c926eaa5fb68de198c8cb91b5847c3c7a976c852` 分享页下载链接改为相对路径跟随访问地址（域名→IPv4/Hub，IPv6 直连→IPv6，不再用 `X-Adep-Direct-Base` 改写页面链接）；r19 `sha256:ca66f8c93b2d5e5a2b03ef3a9c69106ea89d41745c13b3d8caa3851611091a6d` 磁力追加公共 tracker（`bt.extra_trackers`/`bt.auto_public_trackers`）；r18 `sha256:acef09ce4a2bbf3b4bac2bbf6d8c21e0c29e1c9e08b977c58cc21ba8323fa522` 上传量改用 `all_time_upload` 保留累计上传/分享率；r17 `sha256:a0719a44cd15d104397c16a0c80316a228f01264f3ed8e91cc0bde0cfa926a7d` 适配 libtorrent 2.1.3 status 字段（ratio 缺失按上传/下载计算、错误读 error/errc）；r16 `sha256:93ab87c1f2cdb6218981d6a42afa661bef0642d4b4313ba1ba44e1d4aa534ee4`，下载排队等待机制；r15 `sha256:48715ce4ce5e02248079c829fe3a1822ec82050e2d018f9405021a768ca66bfd` DHT announce 补发修复）**：Hub 项目 `torrentseedbox`（id `b192aaf7-0000-4000-8000-000000000000`）；NAS Agent 节点 `48707252-0000-4000-8000-000000000000` / `nas-agent-01`；Service `torrentseedbox` 当前 Release 镜像 `adep/torrentseedbox:r18`（`sha256:acef09ce4a2bbf3b4bac2bbf6d8c21e0c29e1c9e08b977c58cc21ba8323fa522`，当前 Release rev46 / desiredRevision 47；r14 历史 `sha256:421e4c8f…`，历史 r2 `ed1f6a44…`、r3 `558bcb43…`、r4 `552f55ca…`、r5 `b2ddd82f…`、r6 `42782860…`、r7 `71bca2ff…`、r8 `52ee4d4a…`、r9 `cfb796b6…`、r10 `5d0bc49c…`、r11 `724e7459…`、r12 `07c53a50…`、r13 `e1fe78b7…`、r14 `421e4c8f…`；构建上下文 `service/` 经 Hub `POST /api/v1/projects/torrentseedbox/builds`、NAS classic builder，Dockerfile 先由 `oven/bun:1.3.14-alpine` 构建 `service/web/` SPA（npmmirror）再拷到 `/app/static`，Python 依赖含 `libtorrent==2.1.3`、`websockets==17.4`）；声明 ports `http`（8080 `hub_http`）+ `direct`（8080 `ipv6_direct` `publicPort=18080`）、volume `torrentseedbox-data -> /var/lib/torrentseedbox`（宿主 `/vol1/adep/volumes/torrentseedbox-data`）、`secretRefs: ["ADEP_GATEWAY_SECRET"]`、`healthcheck={httpGet:"/healthz",intervalSec:5}`、`placement.labels: ["arch=amd64"]`、`resources={cpu:1,memoryMb:1024}`；容器 `adep-torrentseedbox` uid `10001:10001`、`RestartPolicy=unless-stopped`、宿主 `*:18080` 监听、容器内监听 6881（BT TCP/UDP）。**2026-12-19 M2/S6 生产配置**：已配置真实上游源 `Gitea zh_hans`（`json_url`，priority 10，同步 7,387 条），已自动发布 `exports/zh_hans/ZH_Hans_catalog.json`（19,518,624 B，ETag `"a2b5070d…"`）+ `catalog_diff.json`（19,518,692 B），`https://box.adep.top/catalog/zh_hans/ZH_Hans_catalog.json` 可公开拉取（公网整包 46.14s，`If-None-Match` 304）；`access_token_enabled=false`（令牌已轮换但保持关闭，公网暴露时可开启）；`https://box.adep.top/` 提供 S6 SPA（`/assets/*` 匿名 200 长缓存，未登录 HTML 302 到 Hub 登录），`wss://box.adep.top/api/ws` 经 Hub 网关 + Agent 隧道提供 1s 实时快照（**依赖 Hub 平台修复 commit `336916a993f490963aec3c2e4d0a0e3373d03ea1`：box 子域 WS 升级后跳过项目子域分流**；该修复已推 Gitea main 经 CI 部署生产 Hub）；缓存 `cache/sources/1.json` 与 exports 均位于 `/vol1/adep/volumes/torrentseedbox-data/`，同步后常驻内存约 130 MiB/1 GiB（空闲约 40–45 MiB）。**注意**：Agent 构建上下文解包目录 0700 经 classic builder 会保留到镜像，Dockerfile 须对非 root 运行用户目录显式 `chmod -R a+rX`（TSB `service/Dockerfile` 已对 `/app/app`、`/app/static` 处理）；uvicorn 访问日志对 `/c/{token}`、`/s/{token}` 令牌段脱敏为 `<redacted>`（r6 起，已在真机验证无令牌落日志）；前端发布页对访问令牌做 `••••••••` 掩码显示。**2026-12-19 S5 增强（r9）**：分享访问密码（PBKDF2-HMAC-SHA256 加盐 hash 存 `share_links.password_hash`；`GET /s/{token}` 未验证仅验证页；`POST /s/{token}/verify` 成功种 `tsb_s_<id>` Cookie，`HttpOnly; Path=/s/{token}; SameSite=lax; Max-Age=7d`，https 加 `Secure`，值由共享密钥与令牌+密码 hash HMAC 绑定；未验证下载 401；真机 1 MiB @256 KiB/s=4.044s、全局更大仍 4.023s）、单分享限速 `share_links.download_limit`（与全局取较小值）、`/assets/*` HEAD（匿名 200 Content-Length 740111 长缓存）；数据库迁移新增 `003_share_limits`。 **2026-12-19 S4/D12（r10–r12）**：修复 libtorrent 2.1 文件列表索引 API（过滤 pad 文件）与 fastresume（`handle.save_resume_data(lt.save_resume_flags_t.save_info_dict)` → `pop_alerts` 匹配 `save_resume_data_alert` → `write_resume_data_buf(alert.params)` → `state/<btih>.fastresume`；resume 含 `info` 元数据，重启无 peer 时也能校验本地数据回到做种）；进入 `seeding` 即保存 resume、优雅关闭保存全部句柄。真机在容器内临时启动 tracker(16969)+seeder(16882) 对 `D12 Real Sample` 2,097,292 B 验证下载→做种→分享 Range/完整下载 SHA-256 一致→Hub restart 后无 peer 由 fastresume 1.33s 恢复 `seeding`；**测试脚本/日志/数据均已清理，生产无残留**。D13 定时调度实测：临时源间隔 1h + 容器内回拨 `last_synced_at` 模拟到期，真实 60s 调度 tick 12.9s 自动同步且未重写发布，随后恢复源间隔 null（容器内 `config/app.db` 的 `catalog_sources` 仅测试时写入时间戳）。**2026-12-19 r13 做种并发上限真机验证**：临时 tracker（16969，按 info_hash 返回对应 seeder）+ 两个单种子 libtorrent seeder（16882/16883）真实下载→做种，`bt.max_active_seeds=1` 时较新任务自动暂停 `auto_paused=True`、手工恢复 409 `TSB_MAX_ACTIVE_SEEDS`、上限调高到 2 自动恢复、调低到 1 再次暂停、删除活跃任务自动接替；测试后恢复 `bt.max_active_seeds=0`，任务/分享为空，容器 `/tmp/tsb_seedtest*`、`state/` 与 `data/` 均为空（并移除此前遗留空目录 `fffffffffffffffffffffffffffffffffffffffa`），box `/healthz` 200。**2026-12-19 r14 导入已有数据做种真机验证**：临时 tracker(16969)+三个单种子 seeder(16882–16884) 与 `data/` 下已有数据目录，逐项验证（避免同 IP 多 peer 连接限制）三种导入路径：① 显式 `magnet` 默认全量校验（`data/imports/verifyA`）→ 元数据就绪/校验后 `seeding`、`files` 正确、分享完整 200 与 Range 206 SHA-256 一致；② `seed_mode=true` 跳过校验（`data/imports/verifyB`）→ `seeding` 且分享 SHA-256/206 一致；③ 仅传 `path=data/<btih>`（目录名 infohash）→ 匹配临时目录库记录取标题/topic/magnet → `seeding` 且分享 SHA-256/206 一致；重复导入 200 `duplicate:true`、`path=config` 400 `TSB_IMPORT_PATH_INVALID`、缺磁力且目录名非 infohash 400 `TSB_INVALID_REQUEST`。清理：删除任务（`delete_data=true`）与分享、删除临时目录库行（`games` 恢复 7,387）、停止 seeder、删除 `/tmp/tsb_importtest*`，`/api/tasks` 与 `/api/shares` 为空、`data/` 与 `state/` 为空、`/tmp` 无 `tsb*` 残留。
**2026-12-19 访客只读目录（r27）**：当前镜像 `adep/torrentseedbox:r27`（`sha256:a5d89fecb59d8a2d4737008794ec3c4d89ac2ccc70a419cedd689e7a1bbbe086`，Release rev 66 / desiredRevision 67，image commit `1c9d6b8`）；Hub 网关 commit `5d8406c5`（Gitea CI 部署）新增访客只读游戏目录白名单（`/`、`/games`、GET/HEAD `/api/catalog/games(/<built-in function id>)?`、`/api/catalog/collections`、`/api/media/image`）与目录 API 可选身份；Service 对匿名只读请求裁剪 `has_task/task_id/task_state`、`task=null`、忽略 `has_task` 筛选，写操作与 `/api/me`、任务/分享/源/发布/设置/WS 仍需登录；部署时已恢复 `placement.labels=["arch=amd64"]`（用 Hub API PUT 声明全量配置，避免清掉 placement）。
- **2026-12-22 r56 生产部署**：Hub build `ddd39477-5e59-4e4d-b195-0b1748124c52` 构建 `adep/torrentseedbox:r56`（imageId `sha256:4132553e6e3142d72ff3d07c0fafd65ed2b7254f10c3091853a915f1d891ad15`，源码归档 1,945,600 B，`BUILD_REF=r56`、`BUILD_COMMIT=638fa76b0a2e0eb06e17e148a445b53e992532bc`），Release rev 128 / release `643a325d-3001-4fc3-aad6-d36620b3d5ee`，Service `running`；`https://box.adep.top/healthz` 返回 `build.ref=r56`、`commit=638fa76b…`。镜像 `device-assets` 由构建上下文 `device-agent/dist/` 打入：sysmodule v38（526,706 B，sha256 `a24c1433749e574e4832d6e6e441c7f66a27fd53abd91d0e1c390ccf1523f002`）、bridge nro v2（221,184 B，sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`）；前端 bundle `index-CH8pslIq.js` 含本批 D1–D5 文案（「最近活动」「退出当前游戏」「测试发送」）。adep 网关 commit `d8aa0e701f30c4fa25ad77c8ff243eba9e9382f3`（Gitea main，CI 部署生产）在 `isBoxPublicPath` 放行设备文件传输路径；匿名探测 `/api/devices/me/transfers` 等四个形状到达 TSB 返回 `TSB_DEVICE_UNAUTHORIZED`（设备 token 校验），管理端点 `/api/devices/{id}/...` 仍被网关 `BOX_UNAUTHORIZED` 拦截。
- **Hub 运维 CLI（D11，adep `86ac8548`）**：`adep services list|status <name>|deploy <name>|logs <name>` 均支持 `-p torrentseedbox`（从任意目录指定项目）；`deploy --image adep/torrentseedbox:rN --wait` 会克隆当前最新 Release 的端口/卷/资源/healthcheck/env/secretRefs/placement 配置、以新镜像声明新 Release 并部署，轮询到 `running`（`failed`/`stopped`/超时非零退出）；`logs --tail N [--after-seq M]` 经 Hub 日志流拉取最近容器日志。镜像构建仍由脚本/`adep api POST /api/v1/projects/:projectId/builds` 上传源码 tar 触发，成功后用上述 `deploy --image ... --wait` 发布。**源码 tar 打包约束（r15 实测）**：Agent 侧 tar 解包器只接受未压缩 tar，且头字段须为标准八进制（gzip 压缩包、GNU/PAX 的 base-256 扩展头都会报 `ADEP_INVALID_ARCHIVE`）；用 `python3` 的 `tarfile.open(mode='w', format=tarfile.GNU_FORMAT)` 并对条目归零 `uid/gid`、固定 `mtime`、排除 `node_modules/dist/.venv/__pycache__/.DS_Store/._*` 即可。生产当前 `desiredRevision=36`、current/latest Release `rev 35 adep/torrentseedbox:r14`（D11 CLI 验证 deploy/redeclare 时镜像 r12、期望版本推进到 32；r13 经 build API 构建并部署为 rev33；r14 经 build `cf6cc4ba-f690-4ec8-9dd7-421e454f6b67` 构建并用 `adep services deploy --image adep/torrentseedbox:r14 --wait` 部署为 rev35/desiredRevision36；r14 导入已有数据真机测试后 box `/healthz` 200、任务/分享为空、NAS `data/` 与 `state/` 为空、`games` 行数恢复 7,387）。
- **CI 构建闸门**：根 Dockerfile deps 层必须包含 `COPY packages/agent/package.json packages/agent/`（adep `bd8ef8e0` 已修），否则 Gitea Actions 在 `deps-manifest-gate` 直接失败（2026-12-19 首轮实测）。

## 二、NAS 上部署 adep-agent

### 1. 形态与权限边界

- Agent 运行在 Docker 容器中；通过挂载宿主机 Docker 通道管理同宿主容器/镜像/卷/网络。**挂载 docker.sock 等同接近宿主机 root 权限**——自用场景接受，但必须做以下收敛：
  - 让 Agent 只连接 `docker-socket-proxy`，而非直接挂 `docker.sock`；proxy 仅开启必要端点（containers、images、build、volumes、networks 等，关闭 exec/privileged 等不需要项；具体项按所选 proxy 实现核对并写入部署说明）。
  - Agent 代码强制只操作带 `adep.*` 标签的容器/卷/网络；卷源路径只允许 `/vol1/adep` 下白名单目录。
  - Agent 容器本身不使用 `privileged`、不使用 host network、不使用 host PID、根文件系统可只读（除 `/adep`）。
  - 不把宿主机其他目录挂进 Agent 容器；不将节点密钥写入日志/镜像。

### 2. Compose 示意（NAS 上）

落地模板见 adep 仓 `packages/agent/deploy/docker-compose.yml` 与 `packages/agent/deploy/.env.example`；镜像用 `packages/agent/Dockerfile` 就地构建（境内可加 `--build-arg CN_MIRROR=1 --build-arg DOCKER_IMAGE_REGISTRY=docker.m.daocloud.io`，见 Dockerfile 头注释）：

```yaml
services:
  docker-proxy:
    image: tecnativa/docker-socket-proxy
    environment:
      - CONTAINERS=1
      - IMAGES=1
      - VOLUMES=1
      - NETWORKS=1
      - BUILD=1
      - POST=1
      - VERSION=1
      - EXEC=0
      - PRIVILEGED=0
      - HOST=0
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
    networks: [adep-net]
    restart: unless-stopped

  adep-agent:
    image: adep-agent:local
    environment:
      - ADEP_HUB_URL=wss://adep.example.com/api/v1/agent/tunnel   # 根地址或完整隧道地址均可（自动归一化）
      - ADEP_AGENT_NAME=nas-agent                                 # 可选，节点名（缺省主机名）
      - ADEP_AGENT_LABELS=                                        # 可选，a=b,c=d（placement.labels 匹配用）
      - ADEP_AGENT_STATE_FILE=/adep/agent/state.json              # 节点状态（持久卷，重启复用不重复 join）
      - ADEP_AGENT_TOKEN_FILE=/run/secrets/agent_token            # 一次性加入令牌（仅首次启动读取）
      - ADEP_GATEWAY_SECRET_FILE=/run/secrets/gateway_secret      # 网关共享密钥，与 Hub BOX_GATEWAY_SECRET 同值；仅 secretRefs 声明时注入 Service
      - ADEP_DATA_ROOT=/adep                                      # 容器内数据根
      - ADEP_HOST_DATA_ROOT=/vol1/adep                            # 宿主机数据根（bind mount 源前缀）
      - DOCKER_HOST=tcp://docker-proxy:2375
    secrets:
      - agent_token
      - gateway_secret
    volumes:
      - /vol1/adep:/adep
    networks: [adep-net]
    depends_on: [docker-proxy]
    read_only: true
    tmpfs: [/tmp:rw,noexec,nosuid,size=64m]
    security_opt: [no-new-privileges:true]
    cap_drop: [ALL]
    restart: unless-stopped

networks:
  adep-net:
    name: adep-net

secrets:
  agent_token:
    file: /opt/adep/agent_token
  gateway_secret:
    file: /opt/adep/secrets/gateway_secret   # 权限 600，不入仓库；与 Hub BOX_GATEWAY_SECRET 同值
```

- 容器入口为 `adep-agent start`：首次启动无状态文件时读取令牌文件调 Hub 注册并保存 `/adep/agent/state.json`（0600，含长期节点密钥，不写日志/仓库），随后进入出站 WSS 隧道并执行期望状态对账；重启复用状态文件，不再重复加入。宿主机 `/vol1/adep` 需对容器 uid 10001 可写。
- 镜像内置 Node 22、`docker` CLI 28.5.2 与 `buildx` 0.29.1（供 build 流在容器内构建 Service 镜像）。
- **密钥注入（清债 D1）**：Agent 支持 `ADEP_GATEWAY_SECRET`（环境变量优先）或 `ADEP_GATEWAY_SECRET_FILE`；配置了 secret 文件但不可读/为空时 Agent 启动 fail loud；Service 声明 `secretRefs: ["ADEP_GATEWAY_SECRET"]` 而 Agent 未配置密钥时该 Service 对账失败并记错误（不创建容器）。Agent 仅在 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 时把值注入容器环境变量，并允许该白名单名通过敏感 env 校验；不按 Service 生成/轮换（Phase 2）。
- **镜像重建（清债 D3）**：Agent 镜像自单元 H 后未重建，1b 联调前必须用当前源码重建并 `docker load` 到 NAS，否则缺失 `secretRefs` 注入、健康检查等修复；`packages/agent/deploy/` 模板与 compose 需同步更新。
- **NAS 构建依赖（清债 D9，2026-12-19 实测 done）**：Service 镜像基础 `python:3.11-slim-bookworm`（本地已有）+ apt 默认源 + 清华 pip 源（`PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`，阿里云备用；`libtorrent==2.1.3` manylinux 轮子可装可 import）+ npmmirror（npm）+ `oven/bun:1.3.14-alpine`（本地已有，前端 builder）；两阶段 buildx 冒烟 16s 成功。默认 PyPI 的 `files.pythonhosted.org` 在 NAS 上超时，不可用于 Dockerfile；预构建基础镜像兜底保留备选但不启用。
- **NSZ 转换 Python 依赖（2026-12-22，迁移 020）**：`service/requirements.txt` 新增 `zstandard==0.26.0`（NCZ zstd 解压/块表）与 `pycryptodome==4.8.0`（段 AES-CTR 重加密）；Dockerfile 沿用 `pip install -r requirements.txt`，镜像内自动安装，无需额外系统包。转换器默认路径**不依赖平台持有 `prod.keys`/`title.keys`**（段密钥内嵌 NCZ 段表）；密钥只走环境变量/只读 secret 挂载，不入库、日志、文档示例。转换产物写在数据卷 `data/convert/<job_id>/`，随现有暂存清理口径回收。E1 隔离压测（2026-12-23，未部署）：转换器自身缓冲为单块 64 KiB，zstd 窗口跟随帧内 `window_size` 逐 NCZ 释放，单时刻仅一个 NCZ 解压；阶段 B 不再整包缓存源/产物，实测 1.90 GB 源 → 2.49 GB 产物峰值 RSS ≈31 MiB（8 MiB 窗口帧），1.30 GB 样本 ≈150 MiB（128 MiB 窗口帧），详见 `docs/12` §14、`docs/13` §14。
- **边下边转进度字段（2026-12-22，迁移 021）**：`device_download_jobs` 新增 `convert_mode`（`after_download`/`streaming`）、`convert_progress`、`convert_bytes`、`convert_total`；历史行回填 `after_download/0.0/0/0`。迁移随容器启动自动应用，无需额外环境变量；阶段 B 流式转换随后已在 r71 完成真实 BT 顺序下载在线重叠验证（2026-12-23，见 `docs/13` D29：job #17/task #44，`convert_mode=streaming` 且进度随下载前缀增长，产物 SHA-256 与阶段 A 一致）。

- `adep-net` 是共享 bridge 网络：Agent 容器与 Agent 创建的 TorrentSeedBox 容器都接入该网络，Agent 按容器名访问 Service 的 8080 端口；默认不向宿主机/LAN 暴露 8080。
- Agent 镜像获取：Phase 1 可先在开发机/CI 构建后通过 NAS 本机 `docker load` 导入（镜像 `adep-agent:local`），或放私有 registry/GHCR；镜像本身较小，不占阿里云磁盘。
- 启动顺序：先在 Hub 控制台生成一次性加入令牌 → 写入 NAS 上的 `/opt/adep/agent_token`（权限 600，不入仓库）→ `docker compose up -d` → Agent 自动加入并上线。加入令牌使用一次即失效；节点长期密钥保存在 `/vol1/adep/agent/`。
- Agent 日志：`docker logs adep-agent` 可看连接/心跳/构建/容器事件；Hub 控制台也能经隧道拉取。

- **D3 实测补充（NAS `NAS-01`，2026-12-19，必须按此部署）**：
  - secret 文件属主：compose 非 swarm 的 `secrets.file` 保留源文件属主/权限，容器内 Agent 以 uid/gid `10001` 运行；`/opt/adep/agent_token` 与 `/opt/adep/secrets/gateway_secret` 必须 `chown 10001:10001` 且 `chmod 600`（root:root 600 实测 `EACCES`）；数据根 `/vol1/adep` 需 `chown 10001:10001`、`chmod 700`（挂载到 `/adep`）。
  - 宿主 IPv6 可见性：Agent 容器默认在 `adep-net` bridge 网络命名空间，`/proc/net/if_inet6` 只有 `lo`，直接采集会得到空 IPv6。compose 必须只读挂载 `/proc/1/net/ipv6_route:/host-proc/net/ipv6_route:ro` 与 `/proc/1/net/if_inet6:/host-proc/net/if_inet6:ro` 并设 `ADEP_HOST_PROC_NET=/host-proc/net`（adep `98281e9b` 的 `host.ts` 读该目录；实测上报 `2001:db8:6ce9:8200:f6c7:82be:dcbe:3dc2`）。
  - `docker-proxy`：模板补 `INFO: "1"`（`/info` 只读；`tecnativa/docker-socket-proxy` 在 NAS 经 `docker.1ms.run/tecnativa/docker-socket-proxy:latest` 拉取后本地 tag，因 docker.io 直连超时）。**不要依赖 `GRPC=1`**：HAProxy 会剥离 h2c `Upgrade` 头，`POST /grpc` 返回 500 `no upgrade proto in request`。
  - 构建引擎：`docker buildx build` 的 docker 驱动需要 `/grpc`，socket-proxy 下不可用；模板设 `ADEP_BUILD_ENGINE=classic`（Agent 执行 `DOCKER_BUILDKIT=0 docker build` → Docker API `/build`，实测 Service 镜像构建成功）。buildx 在 NAS 主机直连 socket 仍可用（D9 实测）；若必须容器内 buildx，需换支持 HTTP/2 gRPC 的代理或直挂 docker.sock（安全边界取舍，待决策）。
  - 构建镜像命令（NAS 本地无 docker.io 直连时）：`docker pull docker.m.daocloud.io/library/node:22-slim && docker tag ... node:22-slim`、`docker pull docker.m.daocloud.io/oven/bun:1.3.14-debian && docker tag ...`，再 `docker buildx build --load --platform linux/amd64 --build-arg CN_MIRROR=1 --build-arg DOCKER_IMAGE_REGISTRY=docker.m.daocloud.io --build-arg NODE_IMAGE=docker.m.daocloud.io/library/node:22-slim -t adep-agent:local <context>`。
  - Docker 适配器超时：adep `98281e9b` 后 CLI 缺省 15s、`stop/restart` 请求按 `max(超时, t+5s)` 覆盖容器停止等待；旧 2s 超时会让 `stop?t=10` 误报 `Docker API 请求超时`。

### 3. IPv6 直连配置（Phase 0 实测通过，有条件启用）

- **实测结论**：外部 IPv6 可访问 NAS 的 18080（Python）与 18081（Docker 发布 nginx）——加路由器临时 nft 规则前 TCPLab 返回 closed，加规则后均 open；NAS `curl -6` 出站正常；Docker `-p '[::]:18081:80'` 仅监听 IPv6（本地 IPv4 被拒）。
- **固定端口约定**：Service 容器内 HTTP 仍为 `8080`，IPv6 直连发布到宿主机推荐 `18080/tcp`（可配，避开 NAS 现有 8080 服务）；BT 为 `6881/tcp` 与 `6881/udp`。公网仅暴露公开路由（`/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz` 及匿名分享页所需的 `/assets/*`）；`/api/*` 无 Hub 签名仍被 Service 拒绝。直连 18080 使用明文 HTTP（风险已接受），页面内链接用相对路径；旧 IPv6 地址变化后旧直连链接失效。
- **动态 IPv6 防火墙（已落地）**：路由器 `fw4` 的 `forward` 默认 drop；旧 `kf_all` 规则指向历史地址已失效，且家中前缀/地址会变化（LAN 前缀租期约 2.8 天；NAS 地址 DHCPv6 续租）。**2026-12-18 已安装**：named set `tsb_nas6`（`family=ipv6`、`match=dest_ip`、`reload_set=1`）+ 仅 WAN→LAN、`dest='lan'` 的三条 ACCEPT 规则（`18080/tcp`、`6881/tcp`、`6881/udp`），只允许这三个固定端口；`/usr/sbin/tsb-nas6-sync` 从 `ip -6 neigh show dev br-lan`（按 NAS MAC）、`/tmp/hosts/odhcpd`（`NAS-01` 租约）及可选 hints 文件 `/etc/tsb-nas6-hints` 汇总全局地址，变化时才 `flush set` + 重新 `add element`；cron 每分钟 + `/etc/init.d/tsb-nas6`（S99，已 enable）在启动/reload 时执行。已实测：外部 TCPLab `18080/tcp`、`6881/tcp` open，未放行对照 `18081/tcp` closed；`fw4 reload` 保留 set、`firewall restart` 后由脚本重建；测后 NAS 临时监听已清理。未做路由器整机重启和真实前缀切换等待测试；若 NAS 的 SLAAC 地址在邻居缓存老化后变化且无租约，可由运维写入 `/etc/tsb-nas6-hints` 或由 Agent 侧触发同步兜底。
- **IPv6 巡检与告警（2026-12-19 落地）**：
  - 路由器侧 `/usr/sbin/tsb-ipv6-monitor`（仓库副本 `scripts/router/tsb-ipv6-monitor`，cron `*/5 * * * *`）：检查 LAN 全局前缀、NAS 全局地址（NDP/odhcpd/hints，过滤当前路由前缀）、固定后缀 `::234`、fw4 集合 `tsb_nas6` 含主地址、`forward_wan` 中 3 条 `@tsb_nas6` 规则、经 `[IPv6]:18080/healthz` 200、`6881/tcp` 可连（curl 连接超时/空响应视为端口可达）、`https://box.adep.top/healthz` 200。状态写 `/etc/tsb-ipv6-monitor/state`（`--status` 输出并可 `--json`），仅在状态或前缀变化时追加 `/etc/tsb-ipv6-monitor/events.log` 并 `logger -t tsb-ipv6-monitor`。实测一次巡检约 3.3 s。
  - Mac 侧 `scripts/tsb-ipv6-notify.sh`（安装副本 `~/.local/bin/`，LaunchAgent `~/Library/LaunchAgents/top.adep.tsb-ipv6-notify.plist` 每 300 s 执行）：经 SSH 读路由器 `--json`，与 `~/.local/state/tsb-ipv6-notify.state` 比较，状态变化（ok↔degraded、路由器连续 2 次不可达→unreachable）或前缀变化时用 `lark-cli im +messages-send` 给自己发飞书私信（配置 `~/.config/tsb-ipv6-notify.conf` 的 `LARK_USER_ID`；`--dry-run` 可只打印不发）。注意：执行环境沙箱里的 `lark-cli` 路径在 `~/Library/Application Support/Doubao/.../override_dlcs/bin/`，若该路径变化需改脚本 `LARK_CLI`。Mac 若重启/休眠，告警依赖该 LaunchAgent 再次运行。
  - NAS 侧自愈 `scripts/nas/tsb-ipv6-rs.py` + `tsb-ipv6-rs.service`/`tsb-ipv6-rs.timer`（安装到 `/usr/local/sbin/`、`/etc/systemd/system/`，timer 每 120 s 运行）与 NetworkManager dispatcher `/etc/NetworkManager/dispatcher.d/90-tsb-ipv6-accept-ra`（有线口 `up` 后 3 s 重置 `accept_ra=2` 并立即发 RS）：NAS 的 Docker 开启 IPv6 forwarding 后，NetworkManager 激活结束时 `eth0` 的 `accept_ra` 留在 0，内核不再处理路由器 RA；而路由器 odhcpd 也不周期组播 RA 到有线口，导致路由器重启/前缀变化后固定后缀 `::234` 停留在旧前缀。脚本每 2 分钟确保 `accept_ra=2` 并发送 ICMPv6 RS，路由器回应 RA 后内核自动续期、学习新前缀并生成 `<新前缀>::234`。实测：删除 `::234` 地址后 `systemctl start tsb-ipv6-rs.service`，4 s 内地址与 `proto ra` 路由恢复。
  - 路由器整机重启演练（2026-12-19 20:42，`(sleep 75; /sbin/reboot)`）：路由器 40 s 恢复，前缀 `2001:db8:6c4e:2d00::/64 → 2001:db8:6c72:4a00::/64`；重启后暴露出 NAS 有线口未自动跟随的问题（`tsb-ipv6-monitor` 一度 `degraded`，仅 `suffix234:fail`），`nmcli connection up eth0` 重新激活后立即获得 `2001:db8:6c72:4a00::234`，`tsb-nas6-sync` 更新集合、巡检全 `ok`（primary `2001:db8:6c72:4a00::234`）、Hub 节点 `ipv6=[2001:db8:6c72:4a00::234]`、`https://box.adep.top/healthz` 200、`http://[2001:db8:6c72:4a00::234]:18080/healthz` 200；随后部署上述 NAS RS 自愈消除该类问题。
  - 外部无 IPv6 网络访问直连地址（2026-12-19 20:20 增补）：NAS（`nas-01`）在 Tailscale/Headscale 额外广播子网路由 `2001:db8::/32`（已审批；覆盖该家宽观测到的 PD 前缀 `6ce9:8200/6c4e:2d00/6c72:4a00`），Mac 等 tailnet 客户端自动获得 `2001:db8::/32 → utun1` 路由，可直接访问 `http://[2001:db8:6c72:4a00::234]:18080/s/...`（实测分享页与 `/healthz` 200，约 0.1 s），不接管默认路由、不与 FlClash TUN 冲突。**不要用 Tailscale 出口节点（`--exit-node=nas-01`）给 Mac 提供 IPv6**：出口节点与 FlClash TUN 抢默认路由会导致 IPv4 网页全部超时（2026-12-19 已复现并关闭）。
  - 人工查看：`ssh -p 2233 root@192.168.1.1 /usr/sbin/tsb-ipv6-monitor --status`；Hub 节点 IPv6 以 `GET /api/v1/projects/b192aaf7-0000-4000-8000-000000000000/nodes` 的 `ipv6` 字段为准。
- **Docker 双栈发布**：`-p '[::]:18080:8080'` 只监听 IPv6；若需家庭局域网 IPv4 访问，Agent 创建容器时同时声明 `0.0.0.0:18080 -> 8080` 与 `[::]:18080 -> 8080` 两个 host binding（或由独立双栈监听），公网只走 IPv6。Phase 1 需实际验证同端口双绑定不冲突。
- **地址上报**：Agent 周期采集默认路由接口（当前 `eth0`）的全局 IPv6，上报 Hub 并在地址变化时更新展示与分享直连 URL（Phase 1 已实现：Agent 心跳周期采集默认路由接口全局 IPv6 并上报，Hub 节点 `ipv6` 字段随心跳更新且变化时记 `ipv6_changed` 事件；路由器动态 set 独立更新）。不要选用随机的私有/ULA/Tailscale 地址。**`direct_url` 与 `X-Adep-Direct-Base` 由 Hub 按节点最新 IPv6 动态生成**，Service 不持久化 IPv6。
- **公网验证**：从外部 IPv6 网络（或 TCPLab 等外部 IPv6 探测服务）检查 `18080/tcp` 开放，并 `curl -6 "http://[IPv6]:18080/healthz"`；`6881/tcp+udp` 用 Service 启动后实测。若动态防火墙/上报未就绪，将 `ipv6_direct` 设为 `false`，**退回仅出站做种**（IPv4-only 用户同样仅出站做种，无 BT 入站兜底、无 HTTP 分享兜底；长期验证债见 D10）。

### 4. BT TCP 中转（实验项，默认关闭）

- Hub 固定端口（默认 `16881/tcp`）→ 隧道 `tcp` 流（尚未实现）→ Agent → Service `6881/tcp`。
- **2026-12-19 审查结论**：该中转只能服务单个固定端口，标准 tracker/DHT 只会通告 Service 的 6881 且看到的是家庭出口 IP，没有对等发现机制，无法作为 IPv4-only 用户的入站兜底；**已从默认 compose、1a/1c 验收中移除**，仅保留默认关闭的实验开关。
- **若将来启用实验开关**：参数沿用 `ADEP_BT_RELAY_MAX_KBPS=1024`、`ADEP_BT_RELAY_MONTHLY_BUDGET_GB=100`、一键关闭、超预算拒绝新连接并记录事件；需确认阿里云安全组 `16881/tcp` 放行（历史已放行并实测可达）并实现 `tcp` 隧道流；不属 Phase 1 验收。
- IPv4-only 用户接受限制：仅出站做种，不提供 HTTP 分享兜底或 BT 入站兜底。若未来要重新评估中转，先解决对等发现问题（见 `docs/07-roadmap.md` Phase 2/3）。

### 5. 开发/Phase 0 临时形态（已完成，不作为生产方案）

- Phase 0 已完成（2026-12-18）：临时 nft 规则已删除、临时监听/容器已清理、阿里云 `/tmp` 测试文件已清理；结果见 `docs/11-phase0-validation.md`。无需在生产保留 frp/SSH 反向隧道。
- Mac mini 仅用于本地开发与构建镜像，不长期作为数据面。

## 网络要求

| 项目 | 默认（Phase 1） | 启用 IPv6 直连（Phase 0 已通过，有条件） | 说明 |
| --- | --- | --- | --- |
| 管理端 `/api` | 仅经 `https://box.<域名>`（Hub 登录 + 签名头） | 不能直连访问（无签名被拒） | 保证管理统一入口；Phase 1a 签名密钥为共享密钥 |
| 分享 `/s/*` | 分享页/元数据经 Hub 443（注入 `X-Adep-Direct-Base`，仅用于 API `direct_url`）；页面内下载链接为相对路径：域名访问走 Hub 隧道转发（IPv4），`http://[IPv6]:18080` 访问走 IPv6 直连（r20） | 大文件可用直连页 `http://[IPv6]:18080/s/...` 走 IPv6 直连，不占阿里云带宽 | 域名访问下载经阿里云 3 Mbps 出方向带宽，大文件较慢；**IPv4-only 用户可经域名下载**；直连为明文 HTTP，旧链接随 IPv6 变化失效 |
| 目录源 `/catalog/*` | 经 Hub 443（兼容客户端：首次整包 ~21.8 MB 约 48 s，304 命中流量小） | 可另提供 `http://[IPv6]:18080/catalog/...` 直连（Hub 用注入基地址拼出） | 上游抓取由 NAS 主动出网 |
| BT 入站 | 无（IPv4 中转降级为实验项、默认关闭） | NAS `[IPv6]:6881` TCP/UDP 直连（路由器动态放行已安装） | 出站做种始终可用；IPv4-only 用户仅出站做种 |
| BT TCP 中转 | 实验项，默认关闭（`16881/tcp` 不在默认 compose 监听） | 不依赖 | 不属 Phase 1 验收；启用需实现 `tcp` 流并放行安全组 |
| BT UDP | 无中转；依赖出站/直连 | NAS 动态放行 `6881/udp`（规则已安装，外部 UDP 探测待 1b 联调） | UDP 中转 Phase 2 |
| 上游目录源 | NAS 主动出网；**主源用自建 Gitea 镜像**（`zh_hans` 已就绪，NAS 整包 0.23 s）；GitHub raw/免费镜像不可用 | 同左 | 保留 `local_file` 与多上游；至少准备一个可用源 |
| NAS 出站 WSS | 到 `adep.<域名>:443` | 同左 | 无需路由器端口映射即可建隧道 |
| 阿里云入站/出站 | 80/443 已通；出方向 ~3.6 Mbps、入方向 ≥10 Mbps | 同左 | 出方向是分享与大流量瓶颈，数据面走 NAS IPv6 直连 |

## 给 TorrentShopNX 客户端配置目录源

1. 在 Hub 控制台完成 Service 部署，进入 TorrentSeedBox（`https://box.<域名>`，先登录 Hub）。
2. 「目录源」页添加并启用一个或多个上游源（**推荐使用已就绪的 Gitea 镜像** `https://git.a.jajabjbj.top:6602/a/switch-game-collection/raw/branch/main/zh_hans/ZH_Hans_catalog.json`，同目录 `catalog_diff.json`；也支持 `local_file` 与其他镜像；官方 GitHub raw 在 NAS 实测超时/极慢），完成同步。
3. 「目录发布」页确认 `public_base_url` 为 `https://box.<域名>`，复制客户端配置地址，例如：
   `https://box.<域名>/catalog/zh_hans/ZH_Hans_catalog.json`
   （开启访问令牌后为 `https://box.<域名>/c/<token>/zh_hans/ZH_Hans_catalog.json`；也可另配 IPv6 直连 `http://[IPv6]:18080/catalog/...`）
4. 在 TorrentShopNX 设置中把「目录源 URL」填为上述地址（Hub 域名兼容所有 IPv4-only 客户端；首次整包经阿里云约 48 s，之后依赖 304）。
5. 客户端按自身逻辑：按文件名识别语言与缓存槽位；请求整包用 `If-None-Match` 判断更新；自动请求同目录 `catalog_diff.json` 做增量更新。无需修改 TorrentShopNX 代码。

反向代理（OpenResty）只需透传 `/catalog/*` 与 `/c/{token}/*` 的 `GET/HEAD`，保留 `ETag`、`Last-Modified`、`If-None-Match`，不改写响应体、不强加 gzip。

## 安全设计

1. **Hub 登录**：启用 adep 账号/OIDC 登录并配置管理员白名单；除白名单外访问管理 API 返回 403；首次部署即设置强密码/绑定 OIDC，不暴露默认凭据。
2. **Service 网关注入签名**：Hub 剥离客户端伪造的 `X-Adep-*`；注入带时间戳的 HMAC 签名；Service 校验签名与时间窗；**Phase 1a 共享密钥** `BOX_GATEWAY_SECRET`（Hub）= `ADEP_GATEWAY_SECRET`（Agent 仅当 Service `secretRefs` 声明时注入），缺失 fail loud，不写日志、不入库明文、不入仓库；Phase 1a 不做按 Service 生成/轮换（Phase 2）。公开路由注入 `X-Adep-Direct-Base` + 短签名头，Service 校验时间窗与 HMAC，失败回退相对链接。
3. **公开路由最小化**：`/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz` 免登录且只读；**`/assets/*` 仅静态资源对匿名只读放行**（清债 D1b）；其余路径必须登录。IPv6 直连暴露的宿主机 `18080`（容器 `8080`）同样只能访问公开路由，管理 API 无签名被拒；直连为明文 HTTP（风险已接受）。Hub 大文件分享代理默认关闭（`share.hub_proxy_enabled=false`），只经 Hub 返回分享页与元数据。
4. **Agent/Docker 权限收敛**：使用 docker-socket-proxy；只操作 `adep.*` 标签资源；专属数据目录白名单；Agent 容器非 privileged、无 host network/PID、capabilities 裁剪、根文件系统只读（除 `/adep`）；此风险为自用已接受项，平台化前需 rootless BuildKit/gVisor 等强化。
5. **Service 容器**：非 root 运行、只读根文件系统（除 Volume 与临时目录）、drop capabilities、no-new-privileges；服务 8080 默认只在 `adep-net` 内可达；仅显式声明的 IPv6/BT 端口发布到宿主（宿主机 `18080`、`6881`）；动态 IPv6 防火墙默认拒绝其他入站。
6. **构建安全**：构建上下文与临时目录隔离；构建日志不打印 secret；节点密钥不进入构建上下文；构建超时与取消；不可信 Dockerfile 在自用阶段可接受，平台化前需更强隔离。
7. **分享与目录源**：令牌 128 bit 随机可撤销、可过期、可限次、可选密码；目录源令牌前缀默认关闭，公网暴露时开启并可轮换；路径解析后必须以任务目录为前缀，拒绝 `..` 与符号链接跳出；公开路由只读 `/exports` 与已登记任务目录。
8. **输入校验**：磁力仅接受 `magnet:` 且含合法 `xt=urn:btih:`；上游源 URL 仅允许 http/https，`local_file` 路径解析后必须位于数据根目录内（拒绝越界/绝对外部路径）；请求头禁止控制字符；严格校验请求体。
9. **流量与滥用**：阿里云出方向仅约 3.6 Mbps，**不在 Hub 代理大文件**；BT TCP 中转降级为默认关闭的实验项（启用时沿用 1024 kbps + 月预算 100 GB、非 80/443 端口、可一键关闭）；IPv6 直连分享由 Service 自身限速；阿里云安全组限制 22 来源；证书到期前自动续期。
10. **日志与凭据**：不打印完整磁力私密 tracker 凭据、分享令牌、目录访问令牌、gateway secret、节点密钥；Service uvicorn 访问日志将 `/c/{token}`、`/s/{token}` 令牌段脱敏为 `<redacted>`（r6 起）；错误响应不含堆栈与绝对路径；凭据只通过环境变量/secret 文件/`~/.config` 引用，不入库、不入仓库、不写入文档。
11. **合规提醒**：阿里云大陆节点上 BT 中转可能触发云厂商风控或投诉（已降级为默认关闭的实验项）；仅在合法合规前提下使用，优先 IPv6 直连/出站做种，必要时立即关闭中转。`/healthz` 只返回最小信息。
12. **设备侧权限与限流（E5，已部署 r79）**：设备 Token 重置为管理员操作，须 `confirmed=true` 二次确认，旧 token 立即失效、新 token 仅一次性返回，库内只存哈希/掩码；单设备 ACL 按身份+设备授予 `view/transfer/install/danger` 分级，管理员全权 bypass，被授分级权限的非 admin 可调用对应设备级写接口，未授权设备在接口层 404 防 IDOR、缺权 403；高风险接口（登录/下发/安装/危险动作/Token 重置/传输/合集）按身份+动作+设备内存限流，超限 429；设备侧危险动作与平台记录删除（任务/分享/目录源/游戏库/自建图片/在传上传）服务端强制确认门禁。审计记录不落 token/密码/URL 凭据。限流为进程内存态，多实例不共享计数；D48 单实例口径/单测 + 生产采样（审计库 128 行 0 次 429）闭环；D49 上一版 token 单级保留 `prev_token_*`，`POST …/token/rotate/revert` 闭环前可回滚（无 prev 409 `TSB_NO_PREV_TOKEN`），真机轮换闭环待设备可达窗口（见 `docs/13` §18 D48/D49）。

## 备份与运维

- **Hub**：每日备份现有 adep 数据卷（`/opt/adep` 的 `adep_app-data` / `/app/data`）与配置；TLS 证书由 1Panel OpenResty 管理并纳入备份与到期监控；备份不含游戏数据。不要与现有 `/opt/adep` 生产配置冲突，变更前备份 compose 与数据卷。
- **NAS Volume**：`/vol1/adep/volumes/torrentseedbox/config/`（`config.toml`、`app.db`、`state/`）每日 SQLite 在线备份到同卷或另一磁盘；`data/` 视重要性备份或保留原盘；`cache/`、`exports/` 可重建。
- **监控**：Hub 控制台展示节点在线、Service 健康、Volume 剩余、中转流量与预算；Service 界面展示磁盘剩余、任务数、速率、目录同步失败提示。
- **升级**：Hub 更新镜像重启；Agent 更新镜像重启后自动重连并对账；Service 新 release 由 Agent 重建容器（保留 Volume），失败回滚上一 release。
- **故障恢复**：Agent 失联时 Service 继续做种；Hub 恢复后对账；NAS 重启后 Agent 与 Service 自动拉起，fastresume 恢复；Volume 删除默认延迟清理，可从回收目录恢复。

## 目录权限

- Agent 容器对 `/adep` 读写；对宿主机 Docker 通道只经 proxy 访问。
- TorrentSeedBox 容器对 `/var/lib/torrentseedbox` 读写；分享只读已登记任务目录；`/exports` 只写发布快照。
- 宿主机 `/vol1/adep` 目录属主与权限按 Agent 容器用户设置，禁止全局可写。

- **2026-12-22 r57 生产部署（D22 下载票据哈希入库 + D1 sysmodule v39 资产）**：提交 `59ff939`；`tools/package_service_tar.py` 打包 1,955,840 B（74 文件，含 5 个 `device-assets`：sysmodule v39 527,209 B / sha256 `5df27b74cb0cb7f336f1e2a97f95602f7c5caead83f8670b6bac891cbe2efaef`、bridge v2 221,184 B）。Hub 构建 `adep/torrentseedbox:r57`（build `6efff438-60fd-4ecf-8c68-ffcfa13cc5aa`，`BUILD_REF=r57`、`BUILD_COMMIT=59ff939`）成功，imageId `sha256:fbc1d86b309109115bd46b135b1c72b6f55264dbb35bcf2b967ad9dcf1493f5b`；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r57 --wait` → Release rev 130，Service `running`。线上验证：`/healthz` 返回 `build.ref=r57`、`commit=59ff939`；管理员会话 `/api/device-assets` 显示 `tseed-sysmodule.nsp` v39（527,209 B、sha256 `5df27b74…`）、`tseed-bridge.nro` v2；`/api/devices/sw-qodznsrvkt/transfers` 在新迁移 `016_device_download_ticket_hash.sql` 后正常返回 8 条（历史明文票据表已重建、旧票据失效）；设备在线后应自动领取 `queued` 的 100 MiB 下载 transfer #8。
- **2026-12-22 r58 生产部署（D23 SD 状态透出/写盘前置失败 + FS 会话泄漏修复，sysmodule v40 资产）**：提交 `c86f4f9`；`tools/package_service_tar.py` 打包 1,955,840 B（75 文件，含 5 个 `device-assets`：sysmodule v40 527,680 B / sha256 `3bc0eba49b76aa1392c91dc68fb02acc05ea7f81c96b7fec948c989a7b155aab`、bridge v2 221,184 B / sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`）。Hub 构建 `adep/torrentseedbox:r58`（build `3eb93f8b-af32-4127-b072-532d487c93fc`，`BUILD_REF=r58`、`BUILD_COMMIT=c86f4f9`）成功，imageId `sha256:b5dcd45ca6dc450dd4b6284b7d1e6798635baebb3bc53623104c97ddb6e31050`；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r58 --wait` → Release rev 132，Service `running`（desiredRevision 133）。线上验证：`https://box.adep.top/healthz` 返回 `build.ref=r58`、`commit=c86f4f9`；前端 bundle `index-DcP2KSoR.js` / `index-CdGVoIwY.css`。迁移 `017_device_sd_status.sql` 随容器启动自动应用；`/api/device-assets` 为管理员端点，本轮未在 Hub 管理会话内复核（匿名与 Bearer 均被网关 `BOX_UNAUTHORIZED` 拦截），镜像内资产由 r58 构建上下文 `device-agent/dist/` 打入（manifest v40 / commit `c86f4f9`）。**真机闭环**：v40 nsp 已经 8099 `deploy` 到设备并重启运行，`PONG v40 sd=1 sdfree=35,814,309,888 sdtotal=996,512,038,912`；100 MiB `bigdown.bin` sha256 与 staged 一致，64 KiB 小文件上传/下载回归 MATCH（见 `docs/13` D23 resolved、`docs/15` §13.19）。
- **2026-12-22 r60 生产部署（D4 失败任务自动重试收口；未改设备端）**：提交 `21c0675`；`tools/package_service_tar.py` 打包 2,488,320 B（76 文件，含 6 个 `device-assets`：sysmodule v40、bridge v2、`install_sdcard.py`、`SHA256SUMS.txt`、`manifest.json`、`tseed-sdcard-v40.zip`）。Hub 构建 `adep/torrentseedbox:r60`（build `51388be5-17e2-440a-92e0-aaf50ef46602`，`BUILD_REF=r60`、`BUILD_COMMIT=21c0675`、`BUILD_TIME=2026-12-22T11:27:34+0800`）成功，imageId `sha256:73d2f1c8024bc0ccc4f910659a2d81e146a903ba431024e209887f54f0b449a3`；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r60 --wait` → Release **rev 136**，Service `running`（等待 5.2s）。线上验证：`https://box.adep.top/healthz` 返回 `build.ref=r60`、`commit=21c0675`，commit MATCH；前端 bundle `index-fE5qIXrK.js` / `index-2k4b_PGi.css`，bundle 含「不回放历史失败任务 / 在途重试并发上限」风险文案、无「立即截屏」旧入口。生产只读复核（管理员会话 `GET /api/settings`）：`automation.retry_failed=false`、`max_retries=1`、`timeout_cleanup_sec=1800`、`on_install_done_action=none`，新范围键均为安全默认（空设备/动作白名单、窗口 0、并发 2）；任务清单复核历史 install nomem 失败任务 #7/#8/#9/#11 与 screenshot #27 仍为 `failed`、retries 计数未变，本轮未触发任何真实任务重派。
- **2026-12-22 r61 生产部署（D24 票据 TTL 收紧/设备任务绑定/全终态撤销脱敏 + 运维统计只读 API 与面板；未改设备端）**：提交 `b010798`；`tools/package_service_tar.py` 打包 2,519,040 B（77 文件，含 6 个 `device-assets`：sysmodule v40、bridge v2、`install_sdcard.py`、`SHA256SUMS.txt`、`manifest.json`、`tseed-sdcard-v40.zip`）。Hub 构建 `adep/torrentseedbox:r61`（build `8a467e4b-dab2-4ebb-9e67-5fdcd9e88023`，`BUILD_REF=r61`、`BUILD_COMMIT=b010798`、`BUILD_TIME=2026-12-22T12:35:15+0800`）成功，imageId `sha256:2c65abb955c430a4ad5ea7ee431d976e80a8c72950f01f55a76f46b0eb819ff5`；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r61 --wait` → Release **rev 138**，Service `running`（等待 3062ms）。线上验证：`https://box.adep.top/healthz` 返回 `build.ref=r61`、`commit=b010798`，commit MATCH；前端 bundle `index-qi1ZCW9m.js` / `index-Iv2sZy9L.css`，含「运维统计」面板与 `/api/devices/stats` 调用。只读冒烟（管理员会话 `GET /api/devices/stats`）：`devices.total=1/online=1/offline=0/online_rate=1.0`，`offline_reasons.heartbeat_timeout=28`，`transfers.by_state`：`done=5/395,079,266 B`、`failed=1/4,600 B`、`canceled=2/0 B`，`total=8/395,083,866 B`、`avg_duration_sec=307.2`；匿名访问 `/api/devices/stats` 401 `BOX_UNAUTHORIZED`。迁移 `018_device_ticket_binding.sql` 随容器启动自动应用；本轮未触发任何真实任务重派/关机/重启。**真机回归待解锁窗口**：平台侧新票据绑定与终态撤销脱敏链路由后端单测覆盖；设备在线后按 `tools/verify_after_unlock.py` 清单补 PING/探针读回/大文件 sha256/小文件上传下载，自动关机为人工步骤，脚本不代触发。
- **2026-12-22 r62 生产部署（历史终态任务明文回刷 + 下载传输摘要留存 + 自动关机关闭审计；未改设备端）**：提交 `0935747`；`tools/package_service_tar.py` 打包 2,519,040 B（78 文件，含 6 个 `device-assets`：sysmodule v40、bridge v2、`install_sdcard.py`、`SHA256SUMS.txt`、`manifest.json`、`tseed-sdcard-v40.zip`）。Hub 构建 `adep/torrentseedbox:r62`（build `2502a77c-e8d8-4377-9a6d-a75b6cd0337d`，`BUILD_REF=r62`、`BUILD_COMMIT=0935747`、`BUILD_TIME=2026-12-22T13:34:07+0800`）成功，imageId `sha256:9b4d89f4b0fb5b1c530d5a4d445240e66b806114fb78bd51dd8d644fc53fc80a`；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r62 --wait` → Release **rev 140**，Service `running`（等待 3080ms，desiredRevision 141）。线上验证：`https://box.adep.top/healthz` 返回 `build.ref=r62`、`commit=0935747`，commit MATCH；管理员会话只读冒烟：`GET /api/devices` 200、`GET /api/devices/stats` 200（`devices.total=1/online=0/offline=1`，传输 `done=6/399,273,570 B`、`failed=1/4,600 B`、`canceled=2/0 B`，`total=9/399,278,170 B`、`avg_duration_sec=283.8`）；历史 install 任务 #7–#12 经 `GET /api/devices/sw-qodznsrvkt/tasks` 复核 `nsp_url`/`command` 均已 `<redacted>`，非安装命令（`APP EXIT`/`LS …`/`SHOT`/`PWR`/`PWR OFF`）保持原文。迁移 `019_redact_terminal_task_urls.sql` 随容器启动自动应用；启动日志无 traceback/异常。历史下载传输 #5/#8/#9 的空 `sha256` 为 r62 前遗留（暂存文件已不可得，按字段语义留空）；新链路设备未上报摘要时保留暂存摘要/重算。本轮未触发任何真实任务重派/关机/重启。
- **2026-12-22 r63 生产部署（平台侧 NSZ→NSP 预转换闭环；未改设备端）**：基线提交 `eea94be`；`tools/package_service_tar.py -o /tmp/tsb-r63.tar` 打包 2,549,760 B（80 文件，含 6 个 `device-assets`）。Hub 构建 `adep/torrentseedbox:r63`（build `c77dfffb-e39e-4439-aef7-31b89739c9a9`，`BUILD_REF=r63`、`BUILD_COMMIT=eea94be`、`BUILD_TIME=2026-12-22T15:44:13+0800`）成功，imageId `sha256:2deea5ee492d8b2346b820834d06844c9b14f89adf615ca768fc67d0d58ba819`；`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r63 --wait` → Release **rev 142**，Service `running`；线上 `https://box.adep.top/healthz` 返回 `ref=r63 commit=eea94be`，commit MATCH。迁移 `020_device_nsz_convert.sql` 随容器启动自动应用。**后续代码提交 `af76c22`**（选片 `selected_file` PATCH 复位 + 瞬时传输失败纳入可重试）重打包后两次构建：`95ab6a8c-6193-46af-8c88-4d5b953888a1` failed（构建流 `connection_closed`）；`adb1d699-c413-48a1-8416-d31b992fb67a` queued，等待离线构建节点（fevm1 `100.64.0.2` Tailscale offline、rx 0），截至记录时未构建成功、未部署；生产运行镜像仍为 eea94be r63 rev 142。**超时阈值**：生产运行时设置 `automation.timeout_cleanup_sec` 由 `1800` 调到 `3600`（427.7 MB NSP 在家宽上行 0.25–0.5 MB/s 量级，1800 s 余量不足；代码默认值未改，节点恢复后 `GET /api/settings` 复核读回值）。真机闭环证据与未决项见 `docs/12` r63 第 3 步窗口、`docs/13` D26–D29、`docs/17` B5/B6/B7。
- **2026-12-22 r63 第 4 步收口复核（17:12；fevm1 离线，外部阻塞）**：节点复核 `tailscale status` 显示 `100.64.0.2 fevm1 ... offline, last seen 35m ago, tx 7956 rx 0`；SSH `root@100.64.0.2` 超时；`curl https://box.adep.top/healthz` 返回 503 `BOX_GATEWAY_NO_NODE`（没有在线节点可转发请求）。设备 `sw-qodznsrvkt`（示例 `10.0.99.229:8099`）本地在线：`PONG v40 sd=1 sdfree≈35.65 GiB tls=on`，`push.nsp` 断点 `154,613,840/427,721,476` 保留，心跳 `hbcode=503` 平台不可达。**本轮未做部署/构建/真机闭环**：`af76c22` 镜像仍 queued 未成功，生产运行镜像仍为 eea94be r63 / rev 142；任务 #39 仍 failed（`ERR no response`，rc=1）可 retry；受控夹具（job #9 / 任务 #41 / `data/aaaaaaaa…/`）与 job #6 产物、`data/_backup/1dd5…/` 未清理。本地门禁已跑齐：pytest 278 passed、ruff check app 过、前端 `bun run build` + `e2e:readonly` 全过（证据见 `docs/12` r63 第 4 步收口节）。**解锁复现**：① `python3 tools/package_service_tar.py -o /tmp/tsb-r64.tar`；② 按 `/tmp/tsb_build.js` 口径用新 tag `adep/torrentseedbox:r64`（`BUILD_REF=r64`、`BUILD_COMMIT=af76c22`）构建，避免覆盖在跑 r63；③ `adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r64 --wait`，`/healthz` 核对 commit MATCH、`GET /api/settings` 复核 `timeout_cleanup_sec=3600`；④ 管理员会话 `POST /api/devices/sw-qodznsrvkt/tasks/39/retry` `{"confirmed":true}` 从 154.6 MB 断点 Range 续传，等 `install rc=0`、`APP LIST/APP NAME` 命中 `010081a00ee62000`、落盘/存储变化、job #6 终态；⑤ 清理夹具并回填 12/13/17。未真机验证项不得标 done。
- **2026-12-22 19:16 第 5 步继续收口（fevm1 仍离线；D27 v41 + 阶段 B 已入 origin / GitHub REST 同步）**：本地 `901df72` = origin `main`；github 经 Git Data REST 同步为 commit `508d3eb`（tree `66a13a36` 与本地一致，SHA 因时区编码不同）。待部署镜像基线 `901df72`（含 `af76c22` 选片/瞬时重试、`83d33d6` v41 资产与超时/重试加固、`901df72` 阶段 B 流式转换 + 迁移 021）。节点 `nas-agent-d3` 自 16:26 CST 离线（lastHeartbeat `08:26:16Z`）；同 LAN `fn-evo4-9e75` 到 `100.64.0.2` / `::234` 均不可达，无法远程恢复。解锁后构建/部署命令：`python3 tools/package_service_tar.py -o /tmp/tsb-r64.tar` → `/tmp/tsb_build.js` 以 `imageRef=adep/torrentseedbox:r64`、`BUILD_REF=r64`、`BUILD_COMMIT=901df72` 构建 → `adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r64 --wait` → `/healthz` 核对 `commit=901df72`、`/api/device-assets` 核对 sysmodule v41（527,412 B / `98d2c259…`）→ 任务 #39 retry 续传/清理夹具/回填（步骤详见 `docs/12`「阶段 B + D27 收口复核」）。
- **2026-12-22 r64 生产部署 + 新节点接入（19:55 收尾；设备休眠待续传）**：新增 Hub 节点 `fn-agent-d4`（`100.64.0.5`，id `70bbb97e-0cc8-4fa2-934b-baf009877144`）与 `hp2-agent-d5`（`100.64.0.4`，id `5b425f1c-10cc-40c8-992f-cd22c011ec86`），均 `labels=["arch=amd64"]`、online。**接入要点（复用/运维时注意）**：① 节点 Agent 需与 Service 容器同处 `adep-net` 才能让宿主侧健康探针解析容器名——fn 上以容器 `adep-node-agent`（`--network adep-net --user 10001 --group-add <docker.sock gid>`，数据根 `/vol1/adep`）运行；hp2 上用 systemd `adep-node-agent.service`（`/opt/adep-node/data`，与既有 `adep-edge-agent` 分离）。② fn 的 buildkit 内容库命中 fs-verity 拒读（`require_signatures=1 rejecting unsigned file`），两个新节点统一设 `ADEP_BUILD_ENGINE=classic`；fn 首次 deploy 产生的 `/vol1/adep/volumes/torrentseedbox-data` 空卷可留作弃用（服务已 pin 回 fevm1）。③ 卷目录/父目录属主需与 Agent 运行 uid（10001）一致，父目录不可为 `d---------`。④ 新节点注册令牌与 `gateway_secret` 只走 secret 文件（600，属主 10001），不进仓库/日志。
  - **构建**：`python3 tools/package_service_tar.py -o /tmp/tsb-r64.tar`（2,580,480 B）；build `7d4de834-32a3-45ef-9d8a-2545de87c9d0` 在 fn 成功（`BUILD_REF=r64`、`BUILD_COMMIT=41c4458`，imageId `sha256:2b9e9d7e06dc6423926e36633d91ffb317db7ea5ef58c92ea3c6042ff46f4673`）。fevm1 于 19:29:47 CST 自恢复上线；用同 LAN `10.0.0.234` 从 fn `docker save adep/torrentseedbox:r64 | gzip -1 | ssh root@10.0.0.234 'gunzip | docker load'` 传 r64（约 6.9 s），保留原 49 GB 数据卷。
  - **发布**：`deploy --image r64`（rev 144）首发曾到 fn 空卷；随后 `PUT /api/v1/projects/b192aaf7-5c51-4956-acde-51c0a9ca59f5/services/torrentseedbox` 生成 **rev 147**（同 r64；`placement:{node:"nas-agent-d3",labels:["arch=amd64"]}`）并 `services deploy --release 147` → `running`（等待 4.8 s）。线上 `https://box.adep.top/healthz` → `build.ref=r64`、`commit=41c4458`，commit MATCH；`services status`：desiredRevision 148、current/latest rev 147、`placement.node=nas-agent-d3`；`/api/settings`：`timeout_cleanup_sec=3600`、`on_install_done_action=none`、`retry_failed=false`、`max_retries=1`；`/api/device-assets`：sysmodule v41（527,412 B / `98d2c259…`）；迁移 021 已应用。fevm1 旧卷的 job #6 / 任务 #39 / 设备记录完好；设备休眠离线（`switch_ctl ping` 超时），任务 #39 仍 failed 待设备唤醒后管理员 retry；夹具 job #9 / 任务 #41 / `data/aaaaaaaa…` 已清理。详见 `docs/12`「r64 生产部署与节点扩容收尾」。

- **2026-12-22 r65 部署 + Boomerang Fu 真机安装闭环（20:58；B5 安装/元数据达成，启动待人工确认）**：修复终态脱敏后重试 install 任务未重签票据/重建 `PUSH` 命令（commit `56f74d8`）；`package_service_tar.py -o /tmp/tsb-r65.tar`（2,580,480 B），build `f13fed45-5a1a-4e71-aede-6765043a1798` → imageId `sha256:1e896fbc…97bd`；`deploy --image adep/torrentseedbox:r65 --wait` → **rev 149 running**；`/healthz` 200 `build.ref=r65`、`commit=56f74d8`（MATCH）；`services status`：desiredRevision 150、current/latest rev 149、`placement.node=nas-agent-d3`。`/api/settings` 读回 `on_install_done_action=none`、`timeout_cleanup_sec=3600`、`retry_failed=false`、`max_retries=1`；`/api/device-assets` sysmodule v41（527,412 B / `98d2c259…3e5c`）、bridge v2。真机：任务 #39 retry 发现旧 `/switch/agent/push.nsp` 前缀来自其它产物导致拼错安装成 `0x01179E9B38A60000`（2048 nx.js，不计闭环）；删旧断点后新建 **job #10 / 任务 #40**（magnet 同 btih `1DD5FBB4…`，`title_id=010081a00ee62000`，`convert_mode=after_download`，产物 427,721,476 B `a703104f…`），首次在 92,897,225 B 因 `http 0 rc=7` 失败；管理员 retry 任务 #40（r65 重签票据+重建命令）后 Range 续传至 427,721,476 B，`install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3`（4 NCA：3,584 / 426,754,048 / 176,128 / 783,360 B，meta committed + nsPush rc=0）；task #40/job #10 均 `done`，`device_download_tickets` 0 行；`APP LIST` 命中 `010081a00ee62000` 三条、`APP NAME` → `v=1.4.0 name=Boomerang Fu`；设备 `push.nsp` 已删。清理 job #6 产物 `data/convert/0000000006/`（408 MB）；`data/_backup` 空；job #10 产物暂留。**未验证**：图标占位/启动是否不报错需用户点击确认；阶段 B 真机顺序下载重叠仍未观测。详见 `docs/12` 同节。

- **2026-12-22 r66 部署 + 卸载重装闭环（21:55；v42 源码已构建未部署，视觉待用户确认）**：修复 v41 任务回包捕获污染（`tseed_manage.cpp` `say()` 绕过 `g_disp_capture`、普通查询回包混入任务响应）并升版本 v42（commit `e4abfe3`，`device-agent/sysmodule/tseed-sys.nsp` 527,540 B / sha256 `b75bcf51…84c40`，未部署，`dist`/manifest 仍 v41）；平台 `service/app/retry_policy.py` 新增 `nsp read` 可重试（仅管理员手动 retry，install 不自动重试）+ 单测。门禁：`pytest` **299 passed**、改动文件 `ruff` 过、前端 `npm run build` 过（仓库全量 `ruff check .` 仍有 11 条历史告警）。`package_service_tar.py -o /tmp/tsb-r66.tar`（2,590,720 B，81 文件，assets=6）；Hub 首轮 build `da1d79d5-120b-4fce-a19b-94c955e3e9a1` 因 `server_shutting_down` 失败，重试 `7b0230a5-2512-4f2d-a85c-ddd402057b4c` 成功（`BUILD_REF=r66`、`BUILD_COMMIT=e4abfe3`，imageId `sha256:19a127202cb704a46fa6c8d61e814cdf7a39aba5d28410a0a33a79fce0cc64e5`）；`deploy --image adep/torrentseedbox:r66 --wait` → **rev 151 running**；`/healthz` 200 `ref=r66 commit=e4abfe3` MATCH；`services status` desiredRevision 152、current/latest rev 151、`placement.node=nas-agent-d3`；`/api/settings`：`on_install_done_action=none`、`timeout_cleanup_sec=3600`、`retry_failed=false`、`max_retries=1`；`/api/device-assets` 仍为 sysmodule v41（527,412 B / `98d2c259…3e5c`）、bridge v2。真机：任务 #41 `APP DEL 010081a00ee62000` 设备成功（`metas=1 contents=4 left=-1 ns=0x00000000`、APP LIST 三条消失）但平台因 v41 捕获缺陷记 failed；同磁力新建 job #11/任务 #42（产物 427,721,476 B `a703104f…`），首次在 59,770,544 B 被网关截断（`install rc=-6 nsp read`、回滚 1 NCA），管理员 retry 后 Range 续传至 427,721,476 B：4 NCA 注册、`esImportTicket rc=0`、`nsPushApplicationRecord rc=0`、`push: install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3`，任务 #42/job #11 done、`result_msg` 无污染；`APP LIST` 仅主包 `type=80`，Vivitter `01007ee01d93a000` type80/type81 仍在，`APP NAME` v1.4.0 Boomerang Fu，`sdfree=35,612,983,296`，`push.nsp` 已删。**未验证/待授权**：桌面占位是否消失、点击启动是否不报错需用户确认；若仍占位或部署 v42 需重启 HOME/设备，需先获用户同意；阶段 B 真机顺序下载重叠仍未观测。详见 `docs/12` 同节、`docs/13` D26–D31、`docs/15` §13.28。

- **2026-12-23 r71 生产部署（D28 真实 NCZBLOCK 修复 + D29 流式进度累计；未改设备端）**：commit `c036187`（`service/app/nsz_convert.py` 首段 overlap/输出尺寸/流式进度修复 + tests 回归与 ruff 清理）；`tools/package_service_tar.py -o /tmp/tsb-r71.tar` 打包 2,590,720 B（87 文件，assets=6：sysmodule v43 527,990 B / `00fda357…4208`、bridge v2 等）。Hub build `adep/torrentseedbox:r71` 成功（imageId `sha256:e0c8a71b3c05eb09014df74439c126554098a32499eccd59eb1fa45458a90756`），`adep services deploy torrentseedbox -p torrentseedbox --image adep/torrentseedbox:r71 --wait` → **rev 161 running**（desiredRevision 162，placement `nas-agent-d3`）；`https://box.adep.top/healthz` 200 `r71/c036187`。`/api/device-assets` 仍 v43（527,990 B / `00fda357…4208`）；`/api/settings` 保持 `automation.on_install_done_action=none`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600`。生产 D28/D29 实测证据见 `docs/13` D28/D29 与第十二节、`docs/12` 第十二节；本轮未重启/关机/安装 Switch，未改设备资产。迁移 021 已在既有版本应用，本次无新迁移。
- **2026-12-23 r72 生产部署（E1 大样本流式转换内存优化 + 转换 ETA；未改设备端）**：commit `578e657`（`service/app/nsz_convert.py` 前缀重复解析消除/阶段 B 直写 `.part`/增量哈希/上下文复用 + `service/app/devices.py` ETA + `service/app/migrations/022_device_convert_eta.sql` + 前端 DevicesView 进度/ETA + 单测/文档）。`tools/package_service_tar.py -o /tmp/tsb-r72.tar` 打包 2,600,960 B（82 文件，assets=6：sysmodule v43 527,990 B / `00fda357…4208`、bridge v2 等）。Hub build `adep/torrentseedbox:r72`（build `4dddef89-4ae2-4969-81d5-646352560bf5`，`BUILD_REF=r72`、`BUILD_COMMIT=578e657`）成功，imageId `sha256:d4c0c5abd01f127d0b303e22de58bbe7a980c3e6f25dd56e51e6ab697fa94b9e`；`services deploy` → **rev 163 running**（desiredRevision 164，placement `nas-agent-d3`）。线上复核：`https://box.adep.top/healthz` 200 `r72/578e657`（commit MATCH）；迁移 `022_device_convert_eta` 已应用、`convert_started_at` 列存在；`/api/device-assets` 仍 v43；`/api/settings` 保持 `automation.on_install_done_action=none`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600`；DB 历史 job 仅 #1–#14（`id>14` 为 0）。E1 隔离压测数据与残余观察项见 `docs/12` §14、`docs/13` §14、`docs/17` E1；本轮未改设备、未重启/关机/安装 Switch。
- **2026-12-23 r73 生产部署（E2 合集一键安装 base+patch+DLC；未改设备端）**：commit `536cb4e`（新增 `contentmeta.py`/`bundles.py`/迁移 023/合集路由/前端合集面板 + 测试与文档）。`tools/package_service_tar.py -o /tmp/tsb-r73.tar` 打包 2,672,640 B（85 文件，assets=6 仍 v43）。Hub build `adep/torrentseedbox:r73`（build `dd32340e-b4df-4e1a-8a43-b2874caf20b2`，`BUILD_REF=r73`、`BUILD_COMMIT=536cb4e`）成功，imageId `sha256:25b88c69d286b717d4d8b55a7052a3061fbf813742e291f31798a96dd151ee77`；`services deploy` → **rev 165 running**（desiredRevision 166，placement `nas-agent-d3`）。线上复核：`/healthz` 200 `r73/536cb4e`（commit MATCH）；迁移 `023_device_install_bundles` 已应用、`device_install_bundles`/`device_bundle_items` 表与 `device_download_jobs.source_file_rel` 列存在、合集表 0 行、历史 job 仅 #1–#14；`GET /api/devices/sw-qodznsrvkt/bundles` 200 `{"items":[]}`；`/api/device-assets` 仍 v43（527,990 B / `00fda357…4208`）；`/api/settings` 保持 `automation.on_install_done_action=none`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600`；未改设备、未重启/关机/安装 Switch。E2 详情/验证债见 `docs/12` §15、`docs/13` §15、`docs/17` E2。
- **2026-12-23 r74→r75 生产部署与 sysmodule v44 升级（E3）**：commit `b667e66`。先打包 r74（2,682,880 B，assets 仍 v43）构建 `adep/torrentseedbox:r74`（build `b55c8926-91bb-408a-9e59-19973d4c6c7f`，image `sha256:a99fb271…cf11`）→ **rev 167 running**（崩溃上报/备份回滚工具上线）。随后更新 `device-agent/dist` 为 v44（sysmodule 528,843 B / `e8620665…bcfd6f`；`tseed-sdcard-v44.zip` 507,687 B / `f2097743…76fe`）打包 r75（2,693,120 B，86 文件 assets=6）构建 `adep/torrentseedbox:r75`（build `34c872b6-aec3-40a0-950a-58843de0d329`，image `sha256:6a381f3300593a5a138cea970b835962b0a8fc9c1aee858d6b83b9c33603ba8c`）→ **rev 169 running**（desiredRevision 170，placement `nas-agent-d3`）；`/healthz` 200 `r75/b667e66`；`/api/device-assets` sysmodule **v44** + `tseed-sdcard-v44.zip`；settings 未变；历史 job 仅 #1–#14。sysmodule 升级：报备后执行一次 `tools/switch_ctl.py deploy device-agent/sysmodule/tseed-sys-v44.nsp --want v44`（备份 v43→上传校验→原子切换→重启一次）；`PONG v44 sd=1 tls=on`、心跳 `firmware=v44`、`sd_mounted=1`；`RMDIR /switch/agent/tsb_v43_probe`→`RMDIR rc=0x00000000` 且目录消失；越界/agent 根拒绝；`TREE /switch 4` 不蓝屏；D31 只读任务 #53 并发 PING 无污染、终态 rc=0（测试行已清理）。回滚产物 v43/v41 保留；未关机；D39/D40/D41 未闭环见 `docs/13` §16。

### E3 sysmodule 升级 / 备份 / 回滚步骤（草稿，2026-12-23；待主代理报备后真机验证）

> 基线：线上稳定 sysmodule v43（527,990 B / sha256 `00fda357d2fd4558771be17929ea3ffcec23029e5fb2627926023e8cda714208`）；v44 仅本地候选，未上传/未部署。回滚产物与哈希清单见 `device-agent/sysmodule/backups/artifact-manifest.json`。以下命令均为文档草稿，本轮未对真机执行。

**前置只读核对（不改设备）**：
1. `python3 tools/switch_ctl.py ping` → 确认 `PONG v43 sd=1 tls=on`。
2. `python3 tools/switch_ctl.py preflight --expect v43 --nsp device-agent/sysmodule/tseed-sys-v44.nsp` → 核对基线版本与候选产物大小/可读。
3. `python3 tools/switch_ctl.py backup` → 拉取当前 `exefs.nsp` 到 `device-agent/sysmodule/backups/`，记版本/大小/sha256 到 `manifest.jsonl`，审计写 `audit.jsonl`。

**升级（部署 v44，需主代理授权；只重启一次）**：
1. `python3 tools/switch_ctl.py deploy device-agent/sysmodule/tseed-sys-v44.nsp --want v44`：自动备份基线 → 暂存上传/sha1 校验 → `CPY` 到 `exefs.nsp.new` 校验 → 旧版 `MV` 为 `exefs.old.nsp`、新版 `MV` 为 `exefs.nsp` 校验 → 发一次 `REBOOT`。
2. 等待 150s 内 `PONG v44`，并核对 `sd=1`、`tls=on`；心跳 `firmware=v44`。
3. 真机验证项：`RMDIR /switch/agent/tsb_v43_probe` 成功；`TREE /switch 4` 不蓝屏；任务期间并发 `PING` 不污染回包（D31）；崩溃现场经心跳/`/api/devices/me/crash` 落 `device_crash` 事件（用既有事故日志/可控错误码夹具，不故意制造蓝屏）。

**失败回滚（显式执行，不自动关机）**：
1. 若升级后 8099 未恢复 / PONG 版本不符 / `sd=0` / `tls=off`：先等待重试，**不要二次重启**，更不要关机。
2. 回滚首选 v43：`python3 tools/switch_ctl.py rollback v43 --want v43`（先备份现场取证，再切回保留的 v43 产物并重启一次，核对 `PONG v43 sd=1 tls=on`）；v43 不可用时兜底 v41：`python3 tools/switch_ctl.py rollback device-agent/sysmodule/tseed-sys-v41.nsp --want v41`。
3. 每次 deploy/rollback 都落 `backups/audit.jsonl`（动作、结果、版本、大小、sha256、基线版本）；回滚后把实测结果回填 `docs/12`/`docs/13`/`docs/17`。

**纪律**：禁止自动关机；不改 `on_install_done_action=none`；不删除用户正式游戏；未授权前不 deploy/重启/安装 Switch。

- **2026-12-23 r76 → r77 生产部署（E4 可观测性与告警面板；免重启，未改设备端）**：代码 commit `318dd96` 打包 2,744,320 B / 88 文件 / assets=6（v44）→ Hub build `0ce7dce2-edda-4097-8fb8-bf8ed9f651c1`（image `sha256:1fe6acc36d8e71def2349aa6a5f6a01c7992b2298a2d4c4e48fe4bb99b3e1710`）→ deploy **r76**（declared rev 171 / desired 172，`/healthz` `r76/318dd96`）；迁移 `024_device_storage_snapshots` 已应用，`/api/devices/metrics` 与 `/api/devices/alerts` 200，settings 保持 `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600`，assets 仍 v44。上线巡检发现告警每 5s 重复落库刷屏：`NotificationService.notify` 已落库而 observability 又插一条 + 离线文案动态秒数触发 changed。commit `7a6e431` 修复（notify 已落库不重复插、离线文案固定、按类型/级别判变更、冷却记录每次尝试）并补回归测试（`pytest 374 passed`），重新打包 2,744,320 B → build `4c0f9c6f-d153-4158-9628-8907429d6b38`（image `sha256:7878b58ac3e61c1324beec3f542ea5a5d7a6edfb23c4849af8e28fe30b677c56`）→ deploy **r77**（declared rev 173 / desired 174，`/healthz` `r77/7a6e431`）。清理线上验证期重复 `device_alert` 噪音仅留首条 `sent` 事件，连续观察无新增；`/api/device-assets` 仍 v44；未操作/重启 Switch、未改用户游戏数据。

- **2026-12-23 r78 → r79 生产部署（E5 权限与安全加固 + 告警抖动冷却修复；免重启，未改设备端）**：E5 代码 commit `6b45860` 打包 2,775,040 B / 91 文件 / assets=6（v44）→ Hub build `04440cb1-9cb2-4538-8ef8-d7f4cb48f686`（image `sha256:af807ceafb91d405156a0abee5f937c35d1741f3dff4c933927ca8346dc4d091`）→ deploy **r78**（declared rev 175 / desired 176，`/healthz` `r78/6b45860`）；线上核对迁移 `025_device_acl` 已应用、`device_acl` 表存在 0 行、`GET /api/devices/sw-qodznsrvkt/acl` 200 空列表、`GET /api/me` admin 全权、无确认 `POST …/token/rotate {}` 返回 400 `TSB_CONFIRM_REQUIRED`（未替换生产 token）、settings 保持 `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600`、assets 仍 v44、历史 job 仍 #1–#14。随后发现 E4 告警在设备心跳抖动（offline/online 反复）下一小时产生 18 条 `device_alert`（含 5 次 sent），commit `3288327` 将冷却窗口扩展到 triggered/changed/resolved（同一告警键冷却内不重复落库/外发，到期恢复 reminder/resolved），`pytest 395 passed`；重新打包 2,775,040 B → build `6efe98d7-4682-436f-9b02-017401623e44`（image `sha256:b75ecbbc02f5944176b032b003ce8df38eae43909ef6e8ec238140072736b990`）→ deploy **r79**（declared rev 177 / desired 178，`/healthz` `r79/3288327`）；部署后观察无新增告警事件。未操作/重启/关机/安装 Switch、未删用户正式游戏、未替换生产设备 token。

- **2026-12-23 r80 生产部署（E2 遗留收口：D34 只读浏览/超时回收、D37 复核放行；免重启，未改设备端）**：commit `99d59cb`（`bundles.py` 复核放行/快照自动解除/超时回收、`contentmeta.py` 加密段回退 warning、`main.py` review 路由 + ACL 白名单、`audit.py` 复核审计标签、前端合集只读浏览与放行按钮、`test_bundles.py` 新增 8 例 + 文档回填）。`tools/package_service_tar.py -o /tmp/tsb-r80.tar` 打包 2,785,280 B（91 文件，assets=6 仍 v44，未执行 `package_device_assets.sh`）。Hub build `fdd6720a-4afa-42a3-8305-6e99e63af681`（`BUILD_REF=r80`、`BUILD_COMMIT=99d59cb`）成功，imageId `sha256:a0faf9c01798bcd0e9b171a341dd46e0006ea28b55f79d0857d07fd477a07865`；`services deploy` → **rev 179 running**（desiredRevision 180，placement `nas-agent-d3`）。线上复核：`/healthz` 200 `r80/99d59cb`（commit MATCH）；`GET /api/devices/sw-qodznsrvkt/bundles` 200 `{"items":[]}`；`/api/settings` 保持 `automation.on_install_done_action=none`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600`；assets 仍 v44（528,843 B / `e8620665…bcfd6f`）。门禁：pytest **404 passed**、ruff app+tests 全过、前端 build 成功、readonly e2e 全过。未操作/重启/关机/安装 Switch、未删用户正式游戏、未替换生产设备 token。遗留：D33 真机合集端到端、D35 真实加密 NCA 回退样本，见 `docs/13` §15。

- **2026-12-23 r81 生产部署（E4 遗留收口：D42 告警校准概览、D43 RSS 采样、D44 传输快照、D45 存储日聚合、D46 重试链路 e2e；免重启，未改设备端）**：commit `47d52c4`（14 files，+789/-46；`memory_sampler.py`、迁移 `026_device_observability_samples`、observability 聚合/告警概览/快照/日聚合、devices 链路 RSS 落库/传输快照/存储归档巡检/危险动作重试拒绝、retry_policy 危险动作清单、`test_db.py`/`test_observability.py` 新增、前端传输快照区块与日聚合回退、readonly e2e D46 夹具回归 + 文档回填）。`tools/package_service_tar.py -o /tmp/tsb-r81.tar` 打包 2,816,000 B（93 文件，assets=6 仍 v44，未执行 `package_device_assets.sh`）。Hub build `d330707e-dcbd-4e9d-a684-42831318aebd`（`BUILD_REF=r81`、`BUILD_COMMIT=47d52c4`）成功，imageId `sha256:e5fbe217220c4815e9da9857ec5218c60673a5425bfcf43a6cf47fd17bb6c0f4`；`services deploy` → **rev 181 running**（desiredRevision 182，placement `nas-agent-d3`）。线上复核：`/healthz` 200 `r81/47d52c4`（commit MATCH）；`/api/settings` 保持 `automation.on_install_done_action=none`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600`；`/api/devices/alerts` 200，阈值概览（离线/水位/失败率/最小样本/耗时/连续失败/冷却）与样本概览在线，25 条事件中 13 `deduped`/12 `sent`、active 0；`/api/devices/metrics` 200，存储 61 原始点/日聚合 0 行（尚无超 30 天快照）、转换 `memory_sampling=none`/`peak_memory_rss=null`（迁移前历史空窗不回填）、传输快照 0（无在传）；新列/新表查询 200 即迁移 026 已应用。assets 仍 v44（按打包清单；`/api/device-assets` 对只读身份 403，未在线回读哈希）。门禁：pytest **414 passed**、ruff app+tests 全过、前端 build 成功、readonly e2e 全过。未操作/重启/关机/安装 Switch、未删用户正式游戏、未触碰 Boomerang、未替换生产设备 token。遗留：生产真实触发样本与阈值最终校准待有管理员会话/DB 访问复核；convert-failed Job 重试由后端单测覆盖，见 `docs/13` §17 D42/D46。

- **2026-12-23 r82 生产部署（E5 收口：D48 限流口径/生产采样，D49 Token 回滚安全网；免重启，未改设备端）**：commit `e24493b`（17 files，+259/-23；迁移 `027_device_token_revert` 新增 `prev_token_*` 单级回滚位、`devices.rotate_token` 保留上一版、`revert_token` 回滚、main 路由 `POST …/token/rotate/revert`、audit 规则/标签 `device.token.revert`、ratelimit 多实例不共享口径注释、D48/D49 单测 8 例、打包脚本排除 `.tmp-e2e`、文档同步）。`tools/package_service_tar.py -o /tmp/tsb-r82.tar` 打包 2,816,000 B（94 文件，assets=6 仍 v44，未执行 `package_device_assets.sh`）。Hub build `e5efe523-ef55-42ad-993c-417de12b9ab7`（`BUILD_REF=r82`、`BUILD_COMMIT=e24493b`）成功，imageId `sha256:9b0e30d92de40c23732cae01db22de9859a546c56100340fc561575ee0efa871`；`services deploy` → **rev 183 running**（desiredRevision 184，placement `nas-agent-d3`）。线上复核：`/healthz` 200 `r82/e24493b`（commit MATCH）；`/api/settings` 保持 `automation.on_install_done_action=none`、`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600`；迁移 027 随容器启动应用（startup complete 无报错；revert 路由在线，只读身份 403 `TSB_FORBIDDEN_READONLY` 非 404；409 `TSB_NO_PREV_TOKEN` 分支仅本地单测覆盖）。生产采样：审计库 130 行无 429 / `TSB_RATE_LIMITED`（状态分布 200×52、201×70、400×3、401×2、403×3）；两条本次 revert 探测记为 403 `device.token.revert`，未替换生产设备 token；线上唯一 `device.token.rotate` 为 #126（400 确认门禁拦截）。设备 `sw-qodznsrvkt` 离线（stats online 0/offline 1、`heartbeat_timeout=81`），`switch_ctl.py ping` 5 次只读探测全部不可达（connect timeout / `Network is unreachable`），D49 真机闭环待设备可达窗口。assets 仍 v44（按打包清单；`/api/device-assets` 对只读身份 403，未在线回读哈希）。门禁：pytest **422 passed**、ruff app+tests 全过、前端 build 成功、readonly e2e 全过。未操作/重启/关机/安装 Switch、未删用户正式游戏、未触碰 Boomerang、未替换生产设备 token。

- **2026-12-23 E3 遗留验证债收口演练（D39/D40/D41；未部署生产、未 commit/push、未操作正式游戏）**：基线 HEAD `9d00a78`、平台 r79/`3288327`、设备 v44。**D39 失败/回滚真机演练（2 次重启）**：演练前 `preflight`/`backup` 核对 v44 `e8620665…bcfd6f`、v43 `00fda357…4208`、v41 `98d2c259…3e5c` 哈希；失败注入不重启——`preflight --expect v43` 基线不符 rc=1 无写入，不可达主机 `deploy` 备份阶段中止、审计 `backup failed`+`deploy aborted reason=backup_failed`，exefs 未破坏、坏候选未上机；回滚 v43（重启 #1，07:35:30 CST）→ `PONG v43 sd=1 tls=on`，exefs `00fda357…4208`；恢复 v44（重启 #2，07:40:56 CST）→ `PONG v44 sd=1 tls=on`，exefs `e8620665…bcfd6f`，心跳 `hbcode=200`。期间一次恢复尝试因 8099 瞬断在备份阶段中止（未切换/未重启），网络恢复后一次成功；未关机、未二次重试重启。**D40 受控本地/端到端联调**：真机只读核对 `sys25.log` 12,948 行/765,852 B、`/atmosphere/crash_reports/` 本 PID `010000000000bda2` 四个转储可读；夹具经 `/api/devices/me/crash`（本地 TestClient 临时 DB）落 `device_crash` critical（`2168-0002`/`0x4a8`/PID/摘要）并进 metrics 时间线，无信号文本 `no_signal` 隔离、心跳 200 不阻塞；去重由单测覆盖（重复 `deduped`、仅 1 `sent`）。生产 `device_crash` 行本轮未直读（无管理员会话/DB 访问），留待有会话时复核。**D41 设备端主动崩溃上报 open**：设计可行但本轮未写 C/未构建 v45/未上设备；阻塞与落地门槛见 `docs/13` §16 D41。宿主机 `tools/switch_ctl.py` 加固：`ping_firmware` 捕获 OSError 返回 None、备份审计不再重复 `result` 字段；回归 `pytest 395 passed`、宿主 C 边界/静态测试通过。

- **2026-12-23 D41 v45 主动崩溃上报（受控部署一次；未部署生产、未 commit/push、未操作正式游戏）**：基线设备 v44、平台 r79/`3288327`。实现复用心跳/设备 token 通道：扫描本 PID `010000000000bda2` `/atmosphere/crash_reports/` 转储，头部 ≤16KiB，签名识别 `2168-0002`/`0x4a8`/`abort`/`panic`/`fatal`/`crash`，SD 标记 `crash_reported.mark` 去重、失败下轮重试、不阻塞主循环；待上报缓冲静态全局、转义缓冲走堆。宿主 C 边界 `tools/test_sysmodule_crash.py` + 静态 v45 断言通过，服务 `pytest` **396 passed**；容器 `build_in_docker.sh sysmodule` 构建成功，版本串 `PONG v45`/`firmware=v45`/UA `tseed-sys/v45`/boot `tseed-sys v45` 一致。**重启 #1（v45 唯一一次，08:15:16 CST）**：`preflight --expect v44 --nsp tseed-sys-v45.nsp` OK → `deploy tseed-sys-v45.nsp --want v45`（备份基线→暂存/校验→原子切换→重启一次）→ `PONG v45 sd=1 tls=on`、`hbcode=200`、`boot=35d3`、心跳 `firmware=v45`、`sd_mounted=1`；后续 PING 稳定（`hb=15/18`、`up_s=293`），无前台游戏、无活动下载。**已知局限**：在设备 build #1（530,429 B / sha256 `6ca74f4296cbf5f9a7b890d824a5c93d95cb81783d161fb723bd4b58adebd6a5`）口径为尾部读取、标记写入缺 `fsFileFlush`；源码已修正为头部读取 + flush 落盘，本地重建 build #2（**530,519 B** / sha256 `65bb36e495c083668012d355718b8255cae397fe97f3b0781249166136d789a3`）**尚未部署**（受 v45 单重启预算约束），待 Organizer 验收后下一受控窗口 `deploy --want v45` 升级；v44/v43/v41 回滚产物保留。平台解析已用真机历史转储头部本地复核为 critical（`2168-0002`/`0x4a8`/`bda2`）；生产 `device_crash` 行未直读，待有管理员会话复核。本轮未关机、未二次重启、未改 `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600`、未触碰 Boomerang/其他正式游戏。
