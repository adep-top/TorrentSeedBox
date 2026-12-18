# 06 部署与安全（v2）

## 默认部署基线

| 项目 | 基线 |
| --- | --- |
| Hub | 阿里云（中国大陆、已有备案域名），Docker Compose 运行改造后的 adep Hub + Caddy 边缘 + 固定 BT TCP 中转；只存元数据，不存游戏数据 |
| 数据面 | 家里 NAS 上 Docker Compose 运行 `adep-agent`（容器）+ 可选的 `docker-socket-proxy`；Agent 托管 TorrentSeedBox Service 容器 |
| 数据根 | NAS 宿主机 `/volume1/adep/`（可配），挂载到 Agent 容器 `/adep`；Service Volume 映射到容器 `/var/lib/torrentseedbox` |
| 公网入口 | `https://adep.<域名>`（控制台）与 `https://box.<域名>`（TorrentSeedBox），Caddy 自动证书；安全组放行 80/443 与固定 BT TCP 中转端口（默认 `16881/tcp`） |
| BT | IPv6 直连（Phase 0 实测通过后启用，NAS 发布 6881 TCP/UDP）；阿里云固定 TCP 中转兜底（默认开启，限速 + 月流量预算，可一键关闭）；UDP 中转 Phase 2 |
| 管理登录 | 统一走 Hub 登录（OIDC/管理员白名单）；Service 无独立管理员密码，校验 Hub 网关签名头 |
| 镜像构建 | Agent 容器内 docker CLI + buildx，经宿主机 Docker 通道构建 Service 镜像并 `--load` 到本机 |
| 磁盘保护 | Volume 剩余低于 `50 GB` 暂停新任务并提示，不自动删数据 |
| 开发机 | Mac mini（arm64）仅用于开发、单测与 Phase 0 测试；不再作为生产主节点 |

> 原 v1 的「Mac mini Docker Compose 单机 + 局域网优先」基线已作废，见 `docs/10-review-and-decisions.md`。

## 部署拓扑与前置条件

1. **阿里云**：安全组放行 22（限制来源）、80、443、`16881/tcp`；域名 A 记录指向阿里云公网 IP（备案完成）；磁盘建议 ≥ 20 GB 可用、内存按 adep 实际基线评估（Phase 0 实测，建议至少 2 GB 可用）。
2. **NAS**：支持 Docker 与 docker compose；数据盘挂载路径（如 `/volume1`）；建议剩余空间 ≥ 500 GB 供测试与长期做种；确认架构 `uname -m`（arm64/x86_64）。
3. **路由/宽带**：Phase 0 确认 IPv6 前缀、路由防火墙端口放行、NAS 防火墙；固定 NAS 局域网 IP 方便家庭内访问。
4. **出网**：NAS 需能访问 Hub 443 与外网依赖源；访问 GitHub raw 不通时配置镜像/代理（`catalog_sources.mirrors`）。

## 一、阿里云 Hub 部署

### 1. 组件

- **adep Hub**：基于扩展后的 adep 源码构建镜像（`adep-hub`），运行 API/控制台/节点与服务管理/隧道汇聚（Phase 1 可同机进程；后续拆 `adep-hub-relay`）。
- **Caddy 边缘**：TLS 自动签发、`adep.<域名>` 反代 Hub、`box.<域名>` 交给 Hub gateway 处理服务转发（或 Caddy 将 `box` 全量反代到 Hub 的网关端口）。
- **BT TCP 中转**：Phase 1 由 Hub/relay 固定监听 `16881/tcp`，查表转发到隧道 `tcp` 流；不放在 80/443。
- **数据库**：单机 SQLite（WAL）即可；数据目录挂载卷，定期备份。

### 2. Compose 示意（落地时按 adep 实际入口调整）

```yaml
services:
  adep-hub:
    image: adep-hub:local
    environment:
      - ADEP_PUBLIC_URL=https://adep.example.com
      - ADEP_SERVICE_BASE_URL=https://box.example.com
      - ADEP_BT_RELAY_ENABLED=true
      - ADEP_BT_RELAY_PORT=16881
      - ADEP_BT_RELAY_MAX_KBPS=2048          # 待 Phase 0 实测后定值
      - ADEP_BT_RELAY_MONTHLY_BUDGET_GB=50   # 待 Phase 0 实测后定值
    volumes:
      - /opt/adep/hub/data:/app/data
      - /opt/adep/hub/config:/app/config
    ports:
      - "16881:16881"        # BT TCP 兜底中转（非 80/443）
    restart: unless-stopped

  caddy:
    image: caddy:2
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - /opt/adep/caddy/Caddyfile:/etc/caddy/Caddyfile:ro
      - /opt/adep/caddy/data:/data
      - /opt/adep/caddy/config:/config
    depends_on: [adep-hub]
    restart: unless-stopped
```

Caddy 路由示意：

```text
adep.example.com {
  reverse_proxy adep-hub:8787
}
box.example.com {
  reverse_proxy adep-hub:8787   # 由 Hub gateway 完成登录校验、签名头注入与隧道转发
}
```

- 不建议在 Caddy 层开启对目录源 JSON 的 gzip；不要缓存 `/api/*`；保留 `Range`、`ETag`、`If-None-Match`、`Upgrade` 头。
- 阿里云安全组务必限制 22 来源；`16881/tcp` 可先对测试来源开放，稳定后放开给 BT 客户端；保留一键关闭能力。
- 若 Phase 0 发现阿里云出方向带宽不足，Phase 2 可将 `adep-hub-relay` 独立部署到另一台大带宽 VPS（只做隧道汇聚与中转，不存数据）。

## 二、NAS 上部署 adep-agent

### 1. 形态与权限边界

- Agent 运行在 Docker 容器中；通过挂载宿主机 Docker 通道管理同宿主容器/镜像/卷/网络。**挂载 docker.sock 等同接近宿主机 root 权限**——自用场景接受，但必须做以下收敛：
  - 让 Agent 只连接 `docker-socket-proxy`，而非直接挂 `docker.sock`；proxy 仅开启必要端点（containers、images、build、volumes、networks 等，关闭 exec/privileged 等不需要项；具体项按所选 proxy 实现核对并写入部署说明）。
  - Agent 代码强制只操作带 `adep.*` 标签的容器/卷/网络；卷源路径只允许 `/volume1/adep` 下白名单目录。
  - Agent 容器本身不使用 `privileged`、不使用 host network、不使用 host PID、根文件系统可只读（除 `/adep`）。
  - 不把宿主机其他目录挂进 Agent 容器；不将节点密钥写入日志/镜像。

### 2. Compose 示意（NAS 上）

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
      - ADEP_HUB_URL=wss://adep.example.com/api/v1/agent/tunnel
      - DOCKER_HOST=tcp://docker-proxy:2375
      - ADEP_DATA_DIR=/adep
      - ADEP_AGENT_TOKEN_FILE=/run/secrets/agent_token
    secrets:
      - agent_token
    volumes:
      - /volume1/adep:/adep
    networks: [adep-net]
    depends_on: [docker-proxy]
    restart: unless-stopped

networks:
  adep-net:
    name: adep-net

secrets:
  agent_token:
    file: /opt/adep/agent_token
```

- `adep-net` 是共享 bridge 网络：Agent 容器与 Agent 创建的 TorrentSeedBox 容器都接入该网络，Agent 按容器名访问 Service 的 8080 端口；默认不向宿主机/LAN 暴露 8080。
- Agent 镜像获取：Phase 1 可先在开发机/CI 构建后通过 NAS 本机 `docker load` 导入（镜像 `adep-agent:local`），或放私有 registry/GHCR；镜像本身较小，不占阿里云磁盘。
- 启动顺序：先在 Hub 控制台生成一次性加入令牌 → 写入 NAS 上的 `/opt/adep/agent_token`（权限 600，不入仓库）→ `docker compose up -d` → Agent 自动加入并上线。加入令牌使用一次即失效；节点长期密钥保存在 `/volume1/adep/agent/`。
- Agent 日志：`docker logs adep-agent` 可看连接/心跳/构建/容器事件；Hub 控制台也能经隧道拉取。

### 3. IPv6 直连配置（Phase 0 验证通过后）

- 确认路由下发给 NAS 的是全局 IPv6（`2001:db8:`/`2408:`/`2409:` 等）且前缀稳定或可接受变化；路由器防火墙给 NAS 放行 `6881/tcp`、`6881/udp`，需要直连分享时再放行 Service HTTP 端口（如 `8080/tcp`）。
- 确认 Docker 支持 IPv6 端口发布（宿主机监听 `[::]`）；若 NAS 的 Docker 不支持 `-p [::]:6881:6881`，退化为仅中转与出站做种，或后续由 Agent 以宿主进程转发方式实现（Phase 2）。
- Agent 采集全局 IPv6 地址上报 Hub 展示；地址变化时在 Hub/Serve 设置更新展示地址（DDNS 自动化 Phase 2）。
- 公网验证：从外部 IPv6 网络（如手机蜂窝网络或另一台 IPv6 主机）`curl -6 "http://[IPv6]:8080/healthz"` 与 TCP 6881 连通性测试（详见 `11-phase0-validation.md`）。

### 4. BT TCP 兜底中转

- Hub 固定端口（默认 `16881/tcp`）→ 隧道 `tcp` 流 → Agent → Service `6881/tcp`。
- 默认开启，但受两项约束：`ADEP_BT_RELAY_MAX_KBPS`（总带宽上限，Phase 0 后定值）与 `ADEP_BT_RELAY_MONTHLY_BUDGET_GB`（月流量预算，超限自动拒绝新连接并记录事件）；控制台可一键关闭。
- 建议在 NAS 上由 Service 正常监听 6881（Docker 内），IPv6 发布与中转共用容器端口；两者互不影响。

### 5. 开发/Phase 0 临时形态（不是生产方案）

- Phase 0 未改造 adep 前，可用现成的 frp / SSH 反向隧道 / WireGuard 把 NAS 上的测试端口映射到阿里云，用于测「NAS → 阿里云 → 公网」的 HTTP Range 与 BT 带宽；测完即拆除，不作为交付架构。
- Mac mini 仅用于本地开发与构建镜像，不长期作为数据面。

## 网络要求

| 项目 | 默认（Phase 1） | 启用 IPv6 直连（Phase 0 通过后） | 说明 |
| --- | --- | --- | --- |
| 管理端 `/api` | 仅经 `https://box.<域名>`（Hub 登录 + 签名头） | 不能直连访问（无签名被拒） | 保证管理统一入口 |
| 分享 `/s/*` | 经 Hub 443 网关（流式、限速） | 可经 `http://[IPv6]:8080/s/...` 直连，不占阿里云带宽 | 客户端不支持 IPv6 时仍走 Hub |
| 目录源 `/catalog/*` | 经 Hub 443（MB 级、304 命中流量小） | 可经 IPv6 直连 | 上游抓取由 NAS 主动出网 |
| BT 入站 | 阿里云 `16881/tcp` 中转兜底 | NAS `[IPv6]:6881` TCP/UDP 直连优先 | 出站做种始终可用 |
| BT TCP 中转 | Hub 安全组放行 `16881/tcp` | 可保留兜底或按需关闭 | 限速 + 月流量预算 |
| BT UDP | 无中转；依赖出站/直连 | NAS 放行 `6881/udp` | UDP 中转 Phase 2 |
| 上游目录源 | NAS 出网访问上游/镜像 | 同左 | GitHub raw 不通时配镜像/代理/本地文件 |
| NAS 出站 WSS | 到 `adep.<域名>:443` | 同左 | 无需路由器端口映射即可建隧道 |
| 阿里云入站/出站 | 80/443/16881 入站；出站到 NAS 隧道与互联网 | 同左 | 阿里云出方向带宽是分享与大流量瓶颈 |

## 给 TorrentShopNX 客户端配置目录源

1. 在 Hub 控制台完成 Service 部署，进入 TorrentSeedBox（`https://box.<域名>`，先登录 Hub）。
2. 「目录源」页添加并启用一个或多个上游源，完成同步。
3. 「目录发布」页确认 `public_base_url` 为 `https://box.<域名>`，复制客户端配置地址，例如：
   `https://box.<域名>/catalog/zh_hans/ZH_Hans_catalog.json`
   （开启访问令牌后为 `https://box.<域名>/c/<token>/zh_hans/ZH_Hans_catalog.json`）
4. 在 TorrentShopNX 设置中把「目录源 URL」填为上述地址。
5. 客户端按自身逻辑：按文件名识别语言与缓存槽位；请求整包用 `If-None-Match` 判断更新；自动请求同目录 `catalog_diff.json` 做增量更新。无需修改 TorrentShopNX 代码。

反向代理（Caddy/Nginx）只需透传 `/catalog/*` 与 `/c/{token}/*` 的 `GET/HEAD`，保留 `ETag`、`Last-Modified`、`If-None-Match`，不改写响应体、不强加 gzip。

## 安全设计

1. **Hub 登录**：启用 adep 账号/OIDC 登录并配置管理员白名单；除白名单外访问管理 API 返回 403；首次部署即设置强密码/绑定 OIDC，不暴露默认凭据。
2. **Service 网关注入签名**：Hub 剥离客户端伪造的 `X-Adep-*`；注入带时间戳的 HMAC 签名；Service 校验签名与时间窗；`gateway_secret` 经 Agent secret 注入，不写日志、不入库明文、不入仓库；定期轮换（Phase 2 可自动）。
3. **公开路由最小化**：`/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz` 免登录且只读；其余路径必须登录。IPv6 直连暴露的 8080 同样只能访问公开路由，管理 API 无签名被拒。
4. **Agent/Docker 权限收敛**：使用 docker-socket-proxy；只操作 `adep.*` 标签资源；专属数据目录白名单；Agent 容器非 privileged、无 host network/PID、capabilities 裁剪、根文件系统只读（除 `/adep`）；此风险为自用已接受项，平台化前需 rootless BuildKit/gVisor 等强化。
5. **Service 容器**：非 root 运行、只读根文件系统（除 Volume 与临时目录）、drop capabilities、no-new-privileges；服务 8080 默认只在 `adep-net` 内可达；仅显式声明的 IPv6/BT 端口发布到宿主。
6. **构建安全**：构建上下文与临时目录隔离；构建日志不打印 secret；节点密钥不进入构建上下文；构建超时与取消；不可信 Dockerfile 在自用阶段可接受，平台化前需更强隔离。
7. **分享与目录源**：令牌 128 bit 随机可撤销、可过期、可限次、可选密码；目录源令牌前缀默认关闭，公网暴露时开启并可轮换；路径解析后必须以任务目录为前缀，拒绝 `..` 与符号链接跳出；公开路由只读 `/exports` 与已登记任务目录。
8. **输入校验**：磁力仅接受 `magnet:` 且含合法 `xt=urn:btih:`；上游源 URL 仅允许 http/https 或白名单本地路径（防 SSRF，限制内网地址可选）；严格校验请求体。
9. **流量与滥用**：Hub 分享流限速；BT TCP 中转限速 + 月流量预算；固定非 80/443 端口；可一键关闭；监控连接数与流量；阿里云安全组限制 22 来源。
10. **日志与凭据**：不打印完整磁力私密 tracker 凭据、分享令牌、gateway secret、节点密钥；错误响应不含堆栈与绝对路径；凭据只通过环境变量/secret 文件/`~/.config` 引用，不入库、不入仓库、不写入文档。
11. **合规提醒**：阿里云大陆节点上 BT 中转可能触发云厂商风控或投诉；仅在合法合规前提下使用，优先 IPv6 直连/出站做种，压缩中转使用，必要时立即关闭中转。`/healthz` 只返回最小信息。

## 备份与运维

- **Hub**：每日备份 adep 数据库、配置与 Caddy 证书（`/opt/adep/hub/data`、`config`、`/opt/adep/caddy`）；备份不含游戏数据。
- **NAS Volume**：`/volume1/adep/volumes/torrentseedbox/config/`（`config.toml`、`app.db`、`state/`）每日 SQLite 在线备份到同卷或另一磁盘；`data/` 视重要性备份或保留原盘；`cache/`、`exports/` 可重建。
- **监控**：Hub 控制台展示节点在线、Service 健康、Volume 剩余、中转流量与预算；Service 界面展示磁盘剩余、任务数、速率、目录同步失败提示。
- **升级**：Hub 更新镜像重启；Agent 更新镜像重启后自动重连并对账；Service 新 release 由 Agent 重建容器（保留 Volume），失败回滚上一 release。
- **故障恢复**：Agent 失联时 Service 继续做种；Hub 恢复后对账；NAS 重启后 Agent 与 Service 自动拉起，fastresume 恢复；Volume 删除默认延迟清理，可从回收目录恢复。

## 目录权限

- Agent 容器对 `/adep` 读写；对宿主机 Docker 通道只经 proxy 访问。
- TorrentSeedBox 容器对 `/var/lib/torrentseedbox` 读写；分享只读已登记任务目录；`/exports` 只写发布快照。
- 宿主机 `/volume1/adep` 目录属主与权限按 Agent 容器用户设置，禁止全局可写。