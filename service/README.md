# TorrentSeedBox Service

后端与前端源码所在目录，也是 Docker 构建上下文。顶层说明、快速开始与配置见仓库根 [README.md](../README.md)。

## 目录

```text
service/
├── app/
│   ├── main.py          # FastAPI 入口：路由、鉴权中间件、静态资源/SPA 托管、Range 下载
│   ├── config.py        # 配置加载（环境变量 + config.toml）、鉴权模式解析
│   ├── auth.py          # 网关 HMAC 验签 + 独立部署会话令牌
│   ├── passwords.py     # PBKDF2-HMAC-SHA256 密码哈希
│   ├── cli.py           # `python -m app.cli hash-password | check-config`
│   ├── db.py            # SQLite（WAL）连接、迁移与设置读写
│   ├── engine.py        # libtorrent 引擎封装 + FakeTorrentEngine + UnavailableEngine
│   ├── tasks.py         # 任务生命周期、排队、做种策略、低空间保护、导入做种
│   ├── shares.py        # 分享链接、访问密码、限速、Cookie 校验
│   ├── catalog.py       # 上游目录解析、聚合与查询
│   ├── publish.py       # 目录整包/增量导出、版本历史与回滚
│   ├── media.py         # 目录图片受控代理缓存
│   ├── media_sync.py   # G3 设备相册素材增量同步：后台异步枚举/归档/游标/清单/受控清理
│   ├── media_auto_sync.py # J1 相册定时增量自动同步：既有 5s 循环内到期判定/在途离线跳过/失败告警去重/状态落库
│   ├── torrent_builder.py # 纯 Python 制种（bencode/分片 SHA-1/infohash/magnet）
│   ├── library.py       # 自建游戏库：分片上传、后台制种做种、自建游戏与媒体管理
│   ├── alerts.py        # 运行告警（日志 + 可选飞书 Webhook）
│   ├── audit.py         # 操作审计日志：写接口动作解析、入账与查询
│   ├── settings.py      # 可热生效设置项定义与校验
│   └── web/share.py     # 未构建前端时的最小管理页与分享页
├── web/                 # Vue 3 + Vite + Naive UI 前端（e2e/ 为只读权限 Playwright 回归夹具）
├── tests/               # pytest 单测（不依赖 libtorrent）
├── Dockerfile
├── requirements.txt
└── pyproject.toml
```

## 鉴权

`main.create_app` 根据配置选择中间件行为：

- **standalone**（独立部署）：`POST /api/auth/login` 校验管理员密码（PBKDF2），成功后下发 `tsb_session` HttpOnly Cookie（HMAC-SHA256 签名的 base64url JSON 载荷，默认 7 天）；`POST /api/auth/logout` 清除会话。`/api/me` 匿名返回 `{"authenticated": false, "auth_mode": "standalone"}`。受保护接口未登录返回 401 `TSB_AUTH_MISSING`。登录连续失败 10 次/5 分钟返回 429 `TSB_AUTH_RATE_LIMITED`。
- **gateway**（adep 平台）：校验网关注入的 `X-Adep-User-Id` / `X-Adep-Ts` / `X-Adep-Signature` HMAC 签名（密钥 `ADEP_GATEWAY_SECRET` 或 `TSB_GATEWAY_SECRET`）；不提供密码登录。`/api/me` 额外返回 `hub_url`（`TSB_AUTH_HUB_URL` 或由 `box.<域>` 推导）。`POST /api/auth/logout` 用于「退出登录 / 切换账号」：服务端带 Hub 会话 Cookie 调用 Hub `POST <hub>/api/auth/sign-out` 结束 Hub 会话，回传清除 Cookie，并返回 `{authenticated:false, auth_mode:"gateway", hub_url, login_url, redirect_url}`（`redirect_url` 为 IdP 登出地址或 Hub 登录页 `?callbackURL=<回跳地址>`），前端整页跳转；请求体可带 `{redirect:"/站内路径"}`（默认 `/games`）。只读账号亦允许自助退出。
- WebSocket `/api/ws`：standalone 校验会话 Cookie，gateway 校验网关签名，失败关闭 1008。
- 匿名公开只读：`/api/catalog/games*`、`/api/catalog/collections`、`/api/media/image`；公开页面/资源：`/s/*`、`/catalog/*`、`/c/*`、`/assets/*`、`/healthz`、自建媒体 `/media/custom/*`、种子下载 `/t/*.torrent`。

## HTTP API 概览

统一响应：成功为 `{"status": "ok", ...}` 或业务对象；失败为 `{"error": {"code": "TSB_...", "message": "..."}}`。

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/healthz` | 公开 | 健康检查与构建信息 |
| `GET` | `/api/me` | 两种模式 | 登录状态、鉴权模式、用户信息（gateway 含 `hub_url`）与权限 |
| `POST` | `/api/auth/login` | 公开（仅 standalone） | 独立部署密码登录 |
| `POST` | `/api/auth/logout` | 会话（两种模式） | 退出登录 / 切换账号：standalone 清 Cookie；gateway 代理 Hub 登出并返回跳转地址 |
| `GET` | `/api/tasks` | 登录 | 任务列表与排队状态 |
| `POST` | `/api/tasks` | 登录 | 创建任务（`magnet` 必填，可带 `title`、`priority`、`game_id`、`topic_id`、`download_limit`、`seed_ratio_limit`、`seed_time_limit_hours`） |
| `POST` | `/api/tasks/import` | 登录 | 导入 `data/` 下已有数据做种（支持 `seed_mode` 跳过校验） |
| `GET` | `/api/tasks/{id}` | 登录 | 任务详情（文件列表、进度、分享链接等） |
| `POST` | `/api/tasks/{id}/pause` / `resume` / `recheck` | 登录 | 暂停 / 恢复 / 重校验 |
| `PATCH` | `/api/tasks/{id}` | 登录 | 更新任务优先级/限速/做种策略 |
| `DELETE` | `/api/tasks/{id}?delete_data=false` | 登录 | 删除任务（可选删除本地数据） |
| `GET` | `/api/shares`、`/api/tasks/{id}/share` | 登录 | 分享列表 / 查询任务分享 |
| `POST` | `/api/tasks/{id}/share` | 登录 | 创建分享（`expires_in_hours`、`max_downloads`、`download_limit`、`password`） |
| `DELETE` | `/api/shares/{id}` | 登录 | 撤销分享 |
| `GET/POST/PUT/DELETE` | `/api/catalog/sources...` | 登录 | 上游目录源管理 |
| `POST` | `/api/catalog/sync`、`GET /api/catalog/sync/status` | 登录 | 触发同步 / 查看同步状态 |
| `GET` | `/api/catalog/games`、`/api/catalog/games/{id}`、`/api/catalog/collections` 等 | 公开只读 | 目录搜索、详情与合集 |
| `*` | `/api/library/*`（browse、inspect、uploads、games、publish、jobs） | 登录 | 自建游戏库：目录浏览、分片上传、制种做种、自建游戏详情与封面/截图管理 |
| `GET/PUT/POST` | `/api/publish`、`/api/publish/settings`、`/api/publish/rebuild`、`/api/publish/releases...` | 登录 | 目录发布配置、重建、版本列表与回滚 |
| `GET/PUT` | `/api/settings` | 登录 | 可热生效设置读取与批量更新 |
| `GET` | `/api/audit-logs?limit=&action=&result=&actor=` | 登录（只读可看） | 操作审计日志：写操作与只读被拒记录，支持动作/结果/操作人筛选 |
| `GET` | `/api/system/stats`、`/api/alerts...`、`/api/media/health` | 登录 | 系统统计与运行诊断 |
| `GET/HEAD` | `/s/{token}`、`/s/{token}/{path...}` | 公开（可加密码） | 分享页与文件下载（支持 Range/206） |
| `POST` | `/s/{token}/verify` | 公开 | 提交分享访问密码换取 Cookie |
| `GET/HEAD` | `/catalog/{lang}/{file}`、`/c/{token}/{lang}/{file}` | 公开（可加令牌） | 目录整包与 `catalog_diff.json`（ETag/304、gzip、按历史 ETag 增量） |
| `GET/HEAD` | `/media/custom/{file}`、`/t/{btih}.torrent` | 公开 | 自建游戏封面/截图与 `.torrent` 种子下载 |
| `WS` | `/api/ws` | 登录 | 每秒快照（`system` / `tasks` / `catalog` / `publish`） |
| `GET/POST` | `/api/devices/{device_id}/bundles`、`/preview`、`/{id}`、`/{id}/cancel`、`/{id}/retry`、`/{id}/items/{item_id}/retry` | admin（GET 只读可看） | 合集一键安装（base→patch→DLC）：解析预览、创建、明细时间线、取消、整体/单项重试；详见 `docs/05-api-design.md` §三合集表；迁移 023 |
| `GET` | `/api/devices/{device_id}/diagnostic-pack` | admin / 写权限 | 设备一键诊断包：默认脱敏 ZIP，`?format=json` 返回 JSON；汇总状态/APP LIST 快照/任务/事件/告警/审计/日志尾部，脱敏 token/票据/密钥/密码；`?await_log=true` 实时抓取放宽到 60s 预算，首轮瞬态失败在总预算内补跑一轮（`retried` 标记），默认快速导出不阻塞设备链路、优先携带后台刷新脱敏缓存；只读、不下发设备命令；见 `docs/12` §41、`docs/13` §30 |
| `POST` | `/api/devices/{device_id}/diagnostic-pack/log-refresh` | admin / 写权限 | 后台异步刷新 `sys25.log` 脱敏缓存（202；后台线程只读 LS→GET，60s 预算；成功脱敏入进程内缓存；在途 409；只读 403；审计 `device.diagnostic_log_refresh`） |
| `GET` | `/api/devices/{device_id}/diagnostic-pack/log-refresh` | admin / 写权限 | 查询后台刷新状态（idle/pending/success/failed + 脱敏结果与元数据）；只读 403 |
| `GET` | `/api/devices/{device_id}/media-sync` | view（只读可看） | G3 素材同步状态：游标/清单/已归档字节/错误/`subdir`/`limit`/`progress`（H2 分片进度：stage/已枚举目录/队列剩余/当前子目录/已见·已拉文件与字节/游标/耗时/死目录·失败目录计数）；只读可查 |
| `POST` | `/api/devices/{device_id}/media-sync` | admin / 写权限 | 后台异步触发一轮增量素材同步（202 受理、HTTP 不阻塞；在途 409）；分层枚举（年→月→日，空目录/死目录缓存跳过）+ 后台分片推进（单片目录数/墙钟双预算，`walk_cursor` 持久化可断点续跑）；body `{"subdir":"年/月/日(可选)","limit":1–50}`；只读 403；审计 `device.media_sync.run` |
| `POST` | `/api/devices/{device_id}/media-sync/cleanup` | admin / 写权限 | 清理平台归档副本（`confirmed=true` 门禁，否则 400；仅删平台归档与清单、不产生设备写任务；审计 `device.media_sync.cleanup`） |
| `GET` | `/api/devices/{device_id}/media-sync/items/{item_id}/download` | view（只读可下载） | 下载已归档素材（受控路径校验，拒穿越/符号链接/越界；审计 `device.media_sync.download`） |
| `GET` | `/api/media-auto-sync/status` | view（只读可看） | J1 定时相册同步只读状态：配置回显 + 最近一轮 `last_run_at/last_result/last_reason/next_due_at/devices`；写操作走既有 `/api/settings`；默认关闭 |
| `GET` | `/api/devices/{device_id}/apps/library` | view（只读可看） | 已安装应用库：`q` 搜索、`sort=title_id/name/type/version/size_bytes`、`order=asc/desc`、`type=all/base/patch/dlc/unknown`、`page`/`page_size`；目录 TitleID 精确匹配回填名称/封面，未命中 `matched=false` 保留 TitleID；附来源/版本/补丁标记与数据限制；见 `docs/12` §29 |
| `GET` | `/api/devices/{device_id}/apps/export` | view（只读可导出） | 导出应用清单 `format=json|csv`（CSV 带 UTF-8 BOM），可按 `q`/`type` 筛选；审计 `device.app_library_export`；见 `docs/12` §29 |

## 本地开发

```bash
python3.11 -m venv .venv
.venv/bin/pip install -e '.[dev]'

# 独立模式运行
TSB_DATA_ROOT=/tmp/tsb-dev TSB_ADMIN_PASSWORD=dev-password \
  .venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8080 --workers 1

# 单测
.venv/bin/python -m pytest
```

前端：

```bash
cd web
bun install
bun run dev      # http://localhost:5173，代理 /api /s /catalog /c /assets /healthz 到 127.0.0.1:8080
bun run build    # 产物 dist/，可用 TSB_STATIC_DIR=web/dist 交给后端托管
bun run e2e:readonly  # 只读权限 + 操作日志 E2E（需先构建；Playwright 可用 PLAYWRIGHT_MODULE 指定）

# 设备端部署文件目录（/devices 页下载 sysmodule/bridge/安装脚本；默认仓库 device-agent/dist）
export TSB_DEVICE_ASSETS_DIR=/path/to/TorrentSeedBox/device-agent/dist
```

## 测试约定

- `FakeTorrentEngine` 替代真实 libtorrent，CI/开发机无需安装 libtorrent。
- 网关模式测试通过 `tests.conftest.sign_headers` 构造 `X-Adep-*` 签名；独立模式测试见 `tests/test_standalone_auth.py`。
- 单测通过 `fake_disk_space` 夹具与真实磁盘解耦（默认低空间阈值 50 GB），低空间用例在用例内显式覆写。
- 只读权限回归：`tests/test_admin_access.py`、`tests/test_audit.py`；浏览器控件级回归 `web/e2e/readonly-audit.mjs`（`bun run e2e:readonly`，覆盖只读/管理员全部配置页与操作日志页）。
- 操作审计：`app/audit.py` + 迁移 `009_audit_logs.sql`；中间件统一记录 `/api/*` 写方法，查询接口 `GET /api/audit-logs`。

## 错误码（常见）

| 错误码 | HTTP | 含义 |
| --- | --- | --- |
| `TSB_AUTH_MISSING` | 401 | 未登录 / 缺少网关签名头 |
| `TSB_AUTH_INVALID_CREDENTIALS` | 401 | standalone 密码错误 |
| `TSB_AUTH_RATE_LIMITED` | 429 | 登录失败次数过多 |
| `TSB_AUTH_BAD_SIGNATURE` / `TSB_AUTH_TS_SKEW` | 401 | 网关签名无效 / 时间戳超窗 |
| `TSB_AUTH_HUB_NOT_CONFIGURED` | 503 | gateway 退出登录时未配置且无法推导 Hub 地址 |
| `TSB_AUTH_HUB_UNAVAILABLE` | 502 | gateway 退出登录时 Hub 登出接口不可达或返回失败 |
| `TSB_LOW_DISK_SPACE` | 507 | 数据卷剩余空间低于阈值，拒绝新任务 |
| `TSB_ENGINE_ERROR` / `TSB_ENGINE_UNAVAILABLE` | 503 | libtorrent 引擎错误 / 不可用 |
| `TSB_LIBRARY_*` / `TSB_UPLOAD_*` / `TSB_CUSTOM_GAME_NOT_FOUND` / `TSB_TORRENT_NOT_FOUND` | 400/404/409/413 | 自建游戏库：路径无效/空目录、分片上传偏移或分片超限、媒体过大或数量超限、自建游戏/任务/种子不存在 |
| `TSB_DEVICE_NOT_FOUND` / `TSB_DEVICE_UNAUTHORIZED` / `TSB_DEVICE_CONFIG_UNAVAILABLE` / `TSB_DEVICE_TOKEN_CORRUPT` / `TSB_ASSET_NOT_FOUND` | 404/401/409/500/404 | 设备接入：设备不存在、设备 token 无效、自注册设备无可导出配置（先重置 Token）、token 密文损坏、部署文件不存在/不在白名单 |
| `TSB_NOT_FOUND` | 404 | 资源不存在 |
| `TSB_INVALID_REQUEST` | 400 | 参数校验失败 |

完整设计文档位于仓库 `docs/`（内部设计记录，部分文档包含历史部署环境信息，对外发布前可按需裁剪）。