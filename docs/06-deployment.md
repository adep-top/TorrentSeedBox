# 06 部署与安全

## 默认部署基线

- 目标环境：本机 Mac mini（macOS arm64），Docker Compose 常驻运行。
- 运行根目录：`/Volumes/data/TorrentSeedBox/`，下含 `config/`、`data/`、`cache/`、`exports/`。
- 端口：Web `8080`；BT `6881`（TCP + UDP）。避开本机已有 torrserver 的 `5665`。
- 访问范围：管理端、分享与目录源默认仅局域网；公网按需通过 Cloudflare Tunnel / frp / 端口映射 + DDNS 暴露。
- 7×24 在线：Docker `restart: unless-stopped`；macOS 关闭自动睡眠（系统设置或 `caffeinate`）；路由器为 Mac mini 固定 LAN IP（`public_base_url` 填该地址）。
- 磁盘保护：数据目录所在卷（`/Volumes/data`）剩余低于 `50 GB` 时暂停新任务并在界面提示，不自动删数据。

## 部署形态

### A. 本机运行（开发 / macOS 个人使用）

```text
uv sync
uv run torrentseedbox --config /Volumes/data/TorrentSeedBox/config/config.toml
```

- 前端开发时 `vite dev` 单独起，接口代理到后端；生产由后端托管构建产物。

### B. Docker Compose（默认：本机 Mac mini 常驻）

```yaml
services:
  torrentseedbox:
    build: .
    container_name: torrentseedbox
    ports:
      - "8080:8080"            # Web 管理 + 分享 + 目录源
      - "6881:6881/tcp"        # BT TCP
      - "6881:6881/udp"        # BT UDP / µTP / DHT
    environment:
      - TSB_CONFIG=/config/config.toml
      - TSB_ADMIN_PASSWORD_FILE=/run/secrets/admin_password
    volumes:
      - /Volumes/data/TorrentSeedBox/config:/config     # config.toml、app.db、state/
      - /Volumes/data/TorrentSeedBox/data:/data         # 种子数据（大容量盘）
      - /Volumes/data/TorrentSeedBox/cache:/cache       # 上游目录原文缓存
      - /Volumes/data/TorrentSeedBox/exports:/exports   # 对外发布的目录快照（可重建）
    restart: unless-stopped
```

- 镜像多阶段构建：Node 构建前端 → Python 3.11-slim 安装后端与 libtorrent wheel。
- 数据盘可用独立卷或宿主机目录挂载；迁移时整体拷贝 `config/` 与 `data/`。
- 本机已有 `torrserver` 占用了 `5665`，本工具默认用 `8080`，不冲突；BT 若 `6881` 被占用可在配置中改端口并同步改 compose 端口映射。
- 后续需要公网分享时再在宿主机前置 Nginx/Caddy 或隧道工具并做 TLS，应用代码无需改动。

## 网络要求

| 项目 | 默认（局域网） | 开启公网后（可选） |
| --- | --- | --- |
| BT 端口 | 仅局域网连入即可；路由器放行 6881 TCP/UDP 可提升连通性 | 必须放行 6881 TCP/UDP 或启用 UPnP |
| DHT | 依赖 UDP 6881；不可达仍可通过 Tracker 工作 | 同左，放行后 DHT 更完整 |
| Web 管理端 `/api` | 仅本机/局域网访问 | 必须经 HTTPS 反向代理，建议反代层限制来源或走内网/Tunnel |
| 分享链接 `/s/*` | 局域网地址直接可用 | 经隧道或反代暴露，建议开启分享令牌/限流 |
| 目录源 `/catalog/*` | 填 `http://<LAN IP>:8080/catalog/zh_hans/ZH_Hans_catalog.json` | 经隧道/反代暴露，建议开启令牌前缀 `/c/{token}/...` |
| 上游访问 | 本机需能访问所配置的上游地址（GitHub raw 不通时可配 jsDelivr/GitLab/GitVerse 镜像或本地文件源） | 同左 |

## 给 TorrentShopNX 客户端配置目录源

1. 在 TorrentSeedBox 管理端「目录源」页添加并启用一个或多个上游源，同步完成。
2. 打开「目录发布」页，确认已发布语言与 `public_base_url`，复制客户端配置地址，例如：
   `http://<服务器地址>:8080/catalog/zh_hans/ZH_Hans_catalog.json`
   （开启访问令牌后为 `http://<服务器地址>:8080/c/<token>/zh_hans/ZH_Hans_catalog.json`）
3. 在 TorrentShopNX 的设置中把「目录源 URL」填为上述地址。
4. 客户端会按自身逻辑：根据 URL 中的文件名识别语言与缓存槽位；请求该 URL 并用 `If-None-Match` 判断整包更新；自动请求同目录下的 `catalog_diff.json` 做增量更新。无需修改 TorrentShopNX 代码。

反向代理（Nginx/Caddy）只需透传 `/catalog/*` 与 `/c/{token}/*` 的 `GET/HEAD`，保留 `ETag`、`Last-Modified`、`If-None-Match` 头，不要改写响应内容或强加 gzip。

## 安全设计

1. **管理端认证**：单管理员账号，argon2 密码哈希；首次启动通过环境变量或初始化命令设置；登录失败限速（每 IP 每分钟 5 次）；Session Cookie 设置 `HttpOnly`、`SameSite=Lax`，HTTPS 下 `Secure`。
2. **CSRF**：所有写接口要求 CSRF 令牌，与 Session 绑定。
3. **分享令牌**：128 bit 随机、URL 安全字符；可撤销、可过期、可限次、可选密码；令牌不提供任何写操作或目录外访问。
4. **路径穿越防护**：下载路径 `resolve()` 后必须以任务保存目录为前缀；拒绝符号链接跳出与 `..`。
5. **输入校验**：磁力仅接受 `magnet:` 且含合法 `xt=urn:btih:`；目录源 URL 仅允许 http/https/本地白名单路径；Pydantic 严格校验所有请求体。
6. **资源限制**：单文件分享并发上限、全局限速、磁盘最低剩余空间阈值；limit 类参数设上限防止误填。
7. **凭据管理**：密码哈希、代理凭据只存在运行目录配置文件或环境变量，不提交仓库、不写入日志。
8. **日志脱敏**：不打印完整磁力中的私密 tracker 凭据与分享令牌。
9. **最小暴露**：`/healthz` 只返回 ok；错误响应不包含堆栈与绝对路径。
10. **目录源发布访问控制**：默认只读公开，可通过 `/c/{token}/...` 令牌前缀限制访问并随时轮换；公开路由只读取 `/exports` 下已发布快照，不能访问其他路径；上游源地址仅管理员可配置（防 SSRF 时限制为 http/https 及可选域名白名单）。

## 备份与运维

- 备份对象：`/config`（配置 + app.db + state）。`/data` 可按需保留，缺失时任务可重新下载。
- 数据库建议每日用 SQLite 在线备份（`VACUUM INTO` 或 backup API）到 `/config/backups/`。
- 监控：`/api/system/stats` 提供磁盘剩余、上传速率、任务数；异常（磁盘不足、引擎未就绪、目录同步失败）在界面顶部提示。
- 升级：替换镜像重启即可，数据库迁移在启动时自动执行（版本号表 `schema_migrations`）。

## 目录权限

- 进程用户对 `/data` 需读写权限（下载、校验、删除），对 `/config` 读写，对 `/cache`、`/exports` 读写。
- 分享服务只对 `/data` 下已登记任务的子目录只读访问，不提供任意目录浏览。