# TorrentSeedBox Service

当前进度：**S1 骨架与网关签名、M1 最小切片、M2（S2 目录聚合 + S3 目录发布 + D13 定时调度）、S6 完整 Vue 3 SPA、S5 增强（访问密码 + 单分享限速 + 静态资源 HEAD）、S4/D12 真实小种子下载→做种与重启恢复（libtorrent 2.1 元数据 fastresume）、S4 做种并发上限（`bt.max_active_seeds` 强制 + `auto_paused` 排队）、S4 导入已有数据做种（`POST /api/tasks/import`：默认校验/`seed_mode` 快速做种/目录名 infohash 匹配目录库）均已实现并真机联调（2026-12-19，生产镜像 `r19`）**。已实现 FastAPI、配置、SQLite 迁移（001+002+003+004）、网关签名校验、`/api/me`、`/healthz`、libtorrent 任务引擎、分享（令牌/密码/Cookie/限速/Range）、目录同步/聚合/发布、可热生效设置、`/api/ws`、SPA 静态托管（GET/HEAD）；生产部署：Hub 项目 `torrentseedbox` → Service `torrentseedbox`（`adep/torrentseedbox:r19`，Release rev48 / desiredRevision49，Volume `/vol1/adep/volumes/torrentseedbox-data`，宿主 18080 直连，`https://box.adep.top` 网关）；已配置 `Gitea zh_hans` 真实源（7,387 条）并发布目录。真实种子 `D12 Real Sample` 经 tracker 下载→做种、分享 Range/完整下载与重启恢复已验证，D13 定时调度自动同步已验证，r13 做种并发上限在真机双种子实测通过，r14 导入已有数据做种（`POST /api/tasks/import`：显式磁力默认校验 / `seed_mode` / 目录名 infohash 匹配目录库）真机三场景 `seeding` 且分享 200/206 SHA-256 一致（测试后 NAS `data/` 与 `state/` 清空、`games` 7,387 行恢复）；r15 修复磁力任务停在「获取元数据」（`LibtorrentEngine` 新增 `tsb-dht-kicker` 后台线程：缺元数据每 15s、已停滞无 peer 每 30s 补发 `force_dht_announce`，新/恢复任务延迟 2.5s 首补；`dht_bootstrap_nodes` 增补 4 个公共节点），2026-12-19 生产 rev 40 验证重启 33s 内停滞任务恢复 40 peers/18 seeds、全局下载 ~745 KB/s，单测 79 passed；r16 增加下载排队等待机制（`TaskService._rebalance_downloads`：`bt.max_active_downloads` 满时新任务/手工恢复任务入队 `state=queued` 且引擎暂停，返回 `queue_position`；暂停/删除/下载完成/调整上限触发 FIFO 自动恢复；调低上限时较新活跃任务自动入队；导入做种任务不占下载槽位），生产 rev 42 验证 3/3 活跃时新建任务 201 `queued pos 1` 并清理，单测 82 passed；r17 适配 libtorrent 2.1.3 `torrent_status` 字段（无 `ratio` 时按已上传/已下载计算分享率，错误信息回退 `error`/`errc`）；r18 上传量改用 `all_time_upload`（含 fastresume 恢复的累计上传量，重启后分享率不再归零），真机用独立 leecher 对生产做种任务拉取 4,210,688 B（哈希校验通过），上传速率/Peers/分享率实时更新（uploaded 18,684,756 → 23,957,352，ratio 0.0102 → 0.0130），单测 85 passed；r19 磁力任务追加公共 tracker（`bt.extra_trackers` 默认 8 个 / `bt.auto_public_trackers` 默认 true，运行时合并、设置可热应用，不修改库内/发布磁力），生产 rev 48 部署 running，单测 94 passed；待验证：公网 IPv6 外部客户端直连下载（D12/D10 剩余）、真实 TorrentShopNX 客户端拉取（D13 剩余）、真实 Hub OAuth 浏览器登录回跳（D14）；见 `../docs/07-roadmap.md` 与 `../docs/13-verification-debt.md`。

## 目录

- `app/config.py`：环境变量 + `<data-root>/config/config.toml` 配置加载；`ADEP_GATEWAY_SECRET` 缺失/为空启动 fail loud。
- `app/auth.py`：Hub 网关签名（`/api/*`，HMAC-SHA256 + 时间窗）与直连基地址短签名（`X-Adep-Direct-*`，失败静默忽略）。
- `app/db.py` + `app/migrations/001_init.sql`、`002_catalog.sql`、`003_share_limits.sql`、`004_seed_queue.sql`：SQLite（WAL）初始化与迁移；业务表见 `../docs/04-data-model.md`（002 新增 games.lang/raw_json、catalog_meta.content_hash、published_catalogs(lang) 唯一索引、published_topics；003 新增 share_links.download_limit；004 新增 tasks.auto_paused）。
- `app/engine.py`：libtorrent 2.x 会话适配（`LibtorrentEngine`：magnet、状态/文件列表（兼容 2.1 索引 API 并过滤 `.pad`）、fastresume（`save_resume_data` 告警流 + `save_info_dict` 含元数据）、`seed_mode`（导入已有数据跳过校验直接做种）、限速、暂停/恢复/重校验/移除）；`FakeTorrentEngine` 单测注入；`UnavailableEngine` 未安装兜底（添加任务 503 fail loud）。
- `app/settings.py`：`/api/settings` 可热生效设置（全局下载/上传限速、磁盘阈值、做种开关、活跃下载上限、活跃做种上限 `bt.max_active_seeds`、同步间隔、分享默认有效期/全局限速）校验读写与引擎全局限速热应用；修改 `bt.max_active_seeds` 时触发任务服务重排做种槽位（超出自动暂停 `auto_paused=1`、释放自动恢复）。
- `web/`：Vue 3 + Vite + Naive UI 前端源码（六页面 + WebSocket 实时 + 移动端适配；`bunfig.toml` npmmirror；本地 `bun install && bun run build` 产出 `dist/`，Dockerfile 两阶段自动构建到 `/app/static`）。
- `app/catalog.py`：目录上游源 CRUD/校验（`json_url`/`local_file`、镜像、条件请求、headers 掩码）、抓取/解析/坏条与重复计数、同源/跨源去重合并与稳定 `exported_topic_id`、事务重建 `games`+FTS5、搜索/筛选/分页/详情；`sync_due_sources` 供后台调度。
- `app/publish.py`：按语言流式导出整包与 diff（临时文件原子替换、强 ETag/304/HEAD/IMS、墓碑增删、内容未变不改 ETag）、发布配置/预览/令牌轮换、公开 `/catalog` 与 `/c/{token}` 服务（语言/文件名白名单拒绝穿越）。
- `app/tasks.py`：任务编排（magnet 40 hex/32 base32 解析、`game_id` 支持、btih 去重、`data/<btih>/`、状态回写、PATCH 限速/标题/做种开关、删除可选删数据、重启恢复、进入 `seeding` 时保存 fastresume、做种并发上限重排/`auto_paused` 排队与自动恢复、手工恢复超额 409 `TSB_MAX_ACTIVE_SEEDS`、导入已有数据 `POST /api/tasks/import`（`path` 限 `data/` 下已有非空目录；`magnet`/`game_id` 或目录名 infohash 匹配目录库；默认校验/`seed_mode`；`notes=import:<path>`）、`system_stats`；视图含 `auto_paused`、`notes`）。
- `app/shares.py`：分享链接（创建/撤销/过期/限次/可选访问密码 PBKDF2-HMAC-SHA256 加盐 hash/单分享限速 `download_limit`）、Cookie 名 `tsb_s_<hash>` 与 `HMAC(gateway_secret, token+password_hash)` 校验、有效限速合成（全局与单分享取较小非零值）、文件列表（引擎元数据/目录扫描回退）、路径安全校验、Range/206/416/HEAD/If-Range、下载次数与流量统计、动态 `direct_url`（`X-Adep-Direct-Base` 短签名）。
- `app/web/share.py`：`/` 最小管理页（内联 JS/CSS，磁力输入、2s 轮询进度、暂停/恢复/重校验/删除、创建/撤销分享；不依赖 SPA `/assets/*`）、`render_share_password_form` 密码验证入口页（不泄露标题/文件/链接）与 `/s/{token}` 独立分享页（进度、文件列表与直连/相对下载链接）。
- `app/main.py`：FastAPI 应用工厂 `create_app(settings, engine=None)` 与 `app = create_app()`（uvicorn 入口）；生命周期初始化数据库、构造引擎/目录/发布/设置服务、恢复任务、启动后台定时同步调度（真实进程，60s tick，启动即检查到期源），退出时保存 fastresume；`/api/settings`、`/api/ws`（网关签名鉴权，1s snapshot）、`POST /s/{token}/verify`（密码验证，form/JSON，成功种 Path=/s/{token} 的 HttpOnly Cookie）、`/assets/*` 静态托管（GET/HEAD，长缓存 immutable）与 SPA 路由；分享下载按全局限速节流；安装访问日志令牌脱敏过滤器（`/c/{token}`、`/s/{token}` → `<redacted>`）。

## 配置（环境变量）

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `ADEP_GATEWAY_SECRET` | 是 | 与 Hub `BOX_GATEWAY_SECRET` 同值（Agent 按 `secretRefs: ["ADEP_GATEWAY_SECRET"]` 注入）；缺失/为空直接启动失败 |
| `TSB_DATA_ROOT` | 否 | 数据根，默认 `/var/lib/torrentseedbox`（容器内 Volume 挂载点） |
| `TSB_GATEWAY_MAX_SKEW_SEC` | 否 | 签名时间窗秒，默认 60 |
| `TSB_PUBLIC_BASE_URL` | 否 | 稳定页面地址前缀（默认 `https://box.adep.top`；S3/S5 使用） |

可选 `<TSB_DATA_ROOT>/config/config.toml`（环境变量优先）：

```toml
[gateway]
max_skew_sec = 60

[publish]
public_base_url = "https://box.adep.top"
```

## 接口（S1 + M1 + S2 + S3 + S6 + S5 增强）

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| GET | `/healthz` | 公开 | 存活检查：`{"status":"ok","service":"torrentseedbox","version":"0.1.0"}` |
| GET | `/api/me` | Hub 网关签名 | 返回网关注入身份 `{authenticated,user_id,email,service,permissions}` |
| GET | `/api/tasks` | Hub 网关签名 | 任务实时快照列表（状态/进度/速率/上传/分享率/peers/seeds/大小/分享摘要） |
| POST | `/api/tasks` | Hub 网关签名 | `{game_id}` 或 `{magnet, title?}` 创建；重复 btih 返回 200 `{task, duplicate:true}`；非法磁力 400 `TSB_INVALID_MAGNET`；引擎不可用 503 `TSB_ENGINE_ERROR` |
| POST | `/api/tasks/import` | Hub 网关签名 | 导入 `data/` 下已有数据做种：`{path, magnet? \| game_id?, title?, seed_mode?}`；`path` 须为相对数据根且位于 `data/` 下非空目录（否则 400 `TSB_IMPORT_PATH_INVALID`）；未给 `magnet`/`game_id` 时目录名须为 40 hex/32 base32 infohash 并匹配目录库 `games.btih`；默认全量校验后做种，`seed_mode=true` 跳过校验；重复 btih 200 `duplicate:true`；`notes=import:<path>`（seed_mode 追加 ` (seed_mode)`）；受 507/409 限制 |
| GET | `/api/tasks/{id}` | Hub 网关签名 | 详情（含 `files` 元数据文件列表） |
| PATCH | `/api/tasks/{id}` | Hub 网关签名 | 修改 `download_limit` / `upload_limit`（≥0 整数）、`seeding`（bool）、`title` |
| POST | `/api/tasks/{id}/pause` / `resume` / `recheck` | Hub 网关签名 | 暂停 / 恢复 / 重新校验；暂停/恢复触发做种槽位重排；做种上限满时恢复已完成任务 409 `TSB_MAX_ACTIVE_SEEDS` |
| DELETE | `/api/tasks/{id}?delete_data=false` | Hub 网关签名 | 删除任务；`delete_data=true` 同时删除 `data/<btih>/` 并撤销分享 |
| POST | `/api/tasks/{id}/share` | Hub 网关签名 | `{expires_in_days?, max_downloads?, password?, download_limit?}` 创建分享，返回 `page_url`（`https://box.adep.top/s/{token}`）、`direct_url`（按请求的 `X-Adep-Direct-Base` 短签名头动态生成，缺失为空）、`token`、`password_required`、`download_limit` 等；`password` 1~128 字符（可选，PBKDF2 加盐 hash 不入库）；`download_limit` 单分享限速字节/秒（0 跟随全局，均非零取较小值） |
| GET | `/api/shares` | Hub 网关签名 | 全部分享（状态 active/revoked/expired/exhausted、次数/流量、`password_required`、`download_limit`；`direct_url` 按请求动态生成） |
| DELETE | `/api/shares/{id}` | Hub 网关签名 | 撤销分享（`enabled=0`） |
| GET | `/api/system/stats` | Hub 网关签名 | 引擎就绪、监听端口、任务计数、磁盘剩余、总速率、全局限速配置 |
| GET | `/s/{token}` | 公开 | 独立分享页 HTML：标题/状态/进度/文件列表与下载链接；校验 `X-Adep-Direct-Base`/`-Ts`/`-Signature`（失败回退相对链接）；有密码且未验证时仅返回验证表单（不泄露标题/文件/链接）；不存在/撤销 404、过期/次数耗尽 410 |
| POST | `/s/{token}/verify` | 公开 | 密码验证：接受 form（`password`）或 JSON `{password}`；无密码分享直接 303；错误 401（form HTML 错误提示 / JSON `TSB_SHARE_PASSWORD_INVALID`）；成功 303 回 `/s/{token}` 并种 `tsb_s_<id>` Cookie（`HttpOnly; Path=/s/{token}; SameSite=lax; Max-Age=7d`，https 加 `Secure`；JSON 请求返回 `{verified:true,password_required}`） |
| GET/HEAD | `/s/{token}/{path}` | 公开（受密码保护时需有效 Cookie） | 单文件下载：`Accept-Ranges`、`Range`（206/416）、`If-Range`、`ETag`/`Last-Modified`、`Content-Disposition`；未验证 401 `TSB_SHARE_PASSWORD_REQUIRED`（含 HEAD）；GET 计下载次数/流量；按单分享/全局限速较小值节流；路径穿越与符号链接逃逸拒绝（400 `TSB_INVALID_PATH`） |
| GET/POST | `/api/catalog/sources` | Hub 网关签名 | 上游源列表 / 新增 `{name,type,url,lang,priority?,enabled?,mirrors?,sync_interval_hours?,headers?}`；headers 敏感键返回值掩码 `***` |
| PUT/DELETE | `/api/catalog/sources/{id}` | Hub 网关签名 | 修改（立即重聚合/必要时自动发布）/ 删除并重聚合 |
| POST | `/api/catalog/sources/{id}/test` | Hub 网关签名 | 只抓取解析不入库：`{result:{ok,count,bad_count,duplicate_count,invalid_magnet_count,http_status,duration_ms,sample,error}}` |
| POST | `/api/catalog/sources/{id}/sync` | Hub 网关签名 | 单独同步该源 + 聚合 + 自动发布 |
| POST | `/api/catalog/sync` | Hub 网关签名 | 同步全部启用源（单源失败隔离）+ 聚合 + 自动发布；返回 `{ok,results,aggregate,publish}` |
| GET | `/api/catalog/games` | Hub 网关签名 | 目录查询：`q`（FTS5 前缀 + LIKE 回退）、`genre`、`lang`（源语言或 `interface_lang` 子串）、`min_size`/`max_size`、`has_task`、`sort`（relevance/size_desc/size_asc/updated）、`page`/`page_size`（默认 24，最大 100） |
| GET | `/api/catalog/games/{id}` | Hub 网关签名 | 游戏详情 + 关联任务（`{game,task}`） |
| GET/PUT | `/api/publish` / `/api/publish/settings` | Hub 网关签名 | 发布状态与配置（enabled/public_base_url/languages/access_token_enabled/access_token/auto_publish/items，含 `client_url` 与按直连短签名头生成的 `direct_client_url`）/ 修改配置 |
| POST | `/api/publish/rebuild` | Hub 网关签名 | 立即重建发布文件（内容未变不改 ETag；返回 `{rebuild,publish}`） |
| GET | `/api/publish/preview/{lang}?limit=5` | Hub 网关签名 | 发布前字段检查与前 N 条摘要（limit 1~20） |
| POST | `/api/publish/access-token/rotate` | Hub 网关签名 | 轮换目录访问令牌（旧令牌立即失效） |
| GET/HEAD | `/catalog/{lang}/{FileName}_catalog.json`、`/catalog/{lang}/catalog_diff.json` | 公开 | 已发布目录整包/增量；支持 `If-None-Match`→304、`If-Modified-Since`、ETag、Last-Modified、Cache-Control no-cache；不 gzip；非法语言/文件名/未发布 404；开启令牌后 `/catalog` 404 |
| GET/HEAD | `/c/{token}/{lang}/{FileName}_catalog.json`、`/c/{token}/{lang}/catalog_diff.json` | 公开（令牌） | 令牌前缀目录地址；令牌错误/缺失/旧令牌 404 |
| GET/PUT | `/api/settings` | Hub 网关签名 | 可热生效设置读写（`bt.global_download_limit/upload_limit`、`bt.min_free_space_gb`、`bt.seed_after_download`、`bt.max_active_downloads`、`bt.max_active_seeds`、`catalog.sync_interval_hours`、`share.default_expire_days`、`share.global_download_limit`）；返回 `{"settings":{...}}`；全局限速立即应用到 libtorrent、`bt.max_active_seeds` 立即重排做种槽位，未知键/越界 400 |
| WS | `/api/ws` | Hub 网关签名头 | 每 1 秒推送 `{type:"snapshot",ts,system,tasks,catalog:{meta,sources}}`；未授权关闭 1008 |
| GET/HEAD | `/assets/{path}` | 公开 | SPA 构建产物（JS/CSS 等），`Cache-Control: public, max-age=31536000, immutable`；HEAD 返回 `Content-Length` 无响应体；路径穿越拒绝；未命中 404 |
| GET | `/`、`/games`、`/tasks`、`/shares`、`/sources`、`/publish`、`/settings` | 公开 HTML（登录由 Hub 网关负责） | S6 Vue 3 SPA `index.html`；无构建产物时 `/` 回退 M1 最小管理页；公开分享页 `/s/{token}` 保持独立 HTML |

- `/api/*` 全部经 Hub 网关签名校验：`METHOD\nPATH\nX-Adep-User-Id\nX-Adep-Ts` 的 HMAC-SHA256 与 `X-Adep-Signature` 一致，且 `X-Adep-Ts` 在 ±`gateway_max_skew_sec` 内；签名路径为 origin-form `pathname + search`；缺失/伪造/过期返回 `401 {"error":{"code":"...","message":"..."}}`。
- 直连基地址短签名使用同一密钥：`HMAC-SHA256(secret, "direct-base\n" + base + "\n" + ts)`；失败或缺失时静默忽略，页面用相对链接。直连 18080（无网关头）不会信任客户端伪造头。
- 错误统一信封 `{"error":{"code":"...","message":"..."}}`；未知路由 404 JSON，``/api``、`/catalog`、`/c`、`/s` 不做 SPA 兜底（S6 静态资源 `/assets/*` 后续接入）。

## 本地验证

```bash
cd service
python -m pytest   # 2026-12-19：79 passed（本地无需安装 libtorrent；测试使用 FakeTorrentEngine；catalog 测试含本机回环 HTTP 源；WebSocket/设置/SPA 后端测试与做种并发上限见 test_settings_ws_spa.py；分享密码/单分享限速见 test_shares.py；libtorrent 2.1 文件列表/fastresume/seed_mode 见 test_engine.py；任务导入见 test_tasks.py）
# 或：uv venv && uv pip install -e '.[dev]' && .venv/bin/pytest
ADEP_GATEWAY_SECRET=dev-secret-0123456789 TSB_DATA_ROOT=/tmp/tsb-dev \
  uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8080 --workers 1
```

- 运行时依赖：`requirements.txt` 含 `libtorrent==2.1.3`（容器内清华源安装；本地未安装时 `UnavailableEngine` 兜底，应用可启动但创建任务返回 503 `TSB_ENGINE_ERROR` 并记任务错误）。
- 配置：引擎读取 `settings` 表中 `bt.listen_port`（6881）、`bt.dht/pex/lsd/upnp`、`bt.global_download_limit/upload_limit`、`bt.seed_after_download` 等；目录/发布读取 `catalog.*`、`publish.*` 设置（发布语言默认 `["zh_hans"]`，`access_token_enabled` 默认 false）；设置热更新接口在 S6/S4 增强。
- 目录/发布运行时约定：上游缓存 `cache/sources/<id>.json`；发布快照 `exports/<lang>/<FileName>_catalog.json` 与 `catalog_diff.json`（发布原子替换，缓存/导出位于 Volume 内）；后台每 60s 检查已启用源是否到期（`sync_interval_hours` 或 `catalog.sync_interval_hours` 默认 12h），失败源 30 分钟内不重复自动重试；`POST /api/catalog/sync` 始终手动立即执行。

## 构建

构建上下文为 `service/`（含 `app/` 与 `web/`，打包时排除 `web/node_modules`、`web/dist`、`bun.lock`），由 Hub `POST /api/v1/projects/:projectId/builds`（`imageRef=adep/torrentseedbox:rN`）经 Agent 构建流构建；D9 结论：Python 阶段基础镜像 `python:3.11-slim-bookworm`、pip 固定清华源；Dockerfile 两阶段：`oven/bun:1.3.14-alpine AS web-builder` 用 npmmirror（`web/bunfig.toml`）安装依赖并 `bun run build`，产物拷贝到 `/app/static`。本地前端开发：`cd web && bun install && bun run build`（或 `bun run dev` 代理到本机 8080）。当前生产镜像 `r19`（`sha256:ca66f8c93b2d5e5a2b03ef3a9c69106ea89d41745c13b3d8caa3851611091a6d`，磁力任务追加公共 tracker（`bt.extra_trackers` 默认 8 个 / `bt.auto_public_trackers` 默认 true，设置热应用）；r18 `sha256:acef09ce…` 上传量改用 `all_time_upload` 保留累计分享率；r17 `sha256:a0719a44cd15d104397c16a0c80316a228f01264f3ed8e91cc0bde0cfa926a7d` 修复 ratio/errmsg 字段读取；r15 磁力任务 DHT announce 补发修复；r10 修文件列表 API、r11 修 resume 告警流、r12 加 `save_info_dict` 元数据与确定性读取、r13 做种并发上限、r14 导入已有数据做种、r15 DHT 补发线程）。

- **构建权限注意（2026-12-19 实测）**：Agent classic builder 下构建上下文目录可能以 0700 进入镜像，Dockerfile 必须在 `COPY` 后对非 root 用户目录显式 `chmod -R a+rX`（已对 `/app/app` 处理；否则 uid 10001 运行时报 `PermissionError`）。
- **部署声明**：`ports` 同时声明 `http`（8080、protocol `http`、`exposure=hub_http`，供 `box.adep.top` 网关）、`direct`（8080、protocol `http`、`exposure=ipv6_direct`、`publicPort=18080`，供 IPv6 直连）、`bt-tcp`（6881/tcp、`ipv6_direct`、`publicPort=6881`）与 `bt-udp`（6881/udp、`ipv6_direct`、`publicPort=6881`）；`volumes` 挂载 `/var/lib/torrentseedbox`；`secretRefs: ["ADEP_GATEWAY_SECRET"]`；`healthcheck: {httpGet: "/healthz", intervalSec: 5}`。
- **安全基线（1c 第 10 条抽查，2026-12-19，r15 首查 / r19 复测）**：容器 `user=10001:10001`、`privileged=false`、`network=adep-net`、`ipc=private`、`readOnlyRootfs=true`、`capDrop=["ALL"]`、`capAdd=null`、`securityOpt=["no-new-privileges:true"]`、`devices=null`；端口仅发布 `[::]:6881`（tcp/udp）与 `[::]:18080`（8080）；唯一挂载 `/vol1/adep/volumes/torrentseedbox-data → /var/lib/torrentseedbox` RW。Agent 容器不挂 `docker.sock`（仅 `docker-socket-proxy` 只读挂载 socket）；共享密钥未出现在 Hub/Service/Agent 日志与仓库（README 本文件第 87 行 `dev-secret-0123456789` 与 `tests/test_config.py` 的 `secret-value-123456` 仅为开发/单测占位假值，非真实密钥）。完整证据见 `../docs/12-implementation-progress.md`。
