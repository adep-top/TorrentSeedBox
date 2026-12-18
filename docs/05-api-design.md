# 05 接口设计

## 约定

- 前缀：管理接口 `/api`，公开分享 `/s`，对外目录源 `/catalog`（令牌模式 `/c/{token}`），健康检查 `/healthz`。
- 管理接口使用登录后的 HttpOnly Session Cookie；写操作校验 CSRF 令牌（`X-CSRF-Token` 或同源头）。未登录返回 401。
- `/catalog/*`、`/c/{token}/*`、`/s/*`、`/healthz` 为公开只读接口，不要求登录与 CSRF。
- 请求 / 响应均为 JSON（下载流除外）；时间戳为 Unix 秒；速率单位字节/秒。
- 错误统一格式：`{"error": {"code": "task_not_found", "message": "..."}}`。

## 认证

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/auth/login` | `{username, password}` → 设置会话 Cookie，返回 CSRF 令牌 |
| POST | `/api/auth/logout` | 注销 |
| GET | `/api/auth/me` | 当前登录状态与用户名 |

## 目录

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/catalog/games` | 查询参数：`q`、`genre`、`lang`、`min_size`、`max_size`、`has_task`、`sort`（`relevance / size_desc / size_asc / updated`）、`page`、`page_size`（默认 24，最大 100）。返回条目与总数、可选筛选值 |
| GET | `/api/catalog/games/{id}` | 游戏详情（含截图、简介、磁力、当前关联任务状态） |
| POST | `/api/catalog/sync` | 立即同步：`{}` 同步所有启用的源；`{source_id}` 只同步指定源。返回各源结果（新增 / 更新 / 删除 / 错误） |
| GET | `/api/catalog/sources` | 列出全部上游源：配置、启用状态、优先级、上次同步时间、状态、条目数、最近错误、是否命中缓存（304） |
| POST | `/api/catalog/sources` | 新增上游源：`{name, type, url, mirrors?, lang, priority?, enabled?, sync_interval_hours?, headers?}` |
| PUT | `/api/catalog/sources/{id}` | 修改上游源（含启停、调优先级、换地址/镜像、改语言标签） |
| DELETE | `/api/catalog/sources/{id}` | 删除上游源（其贡献的条目在下次聚合时移除） |
| POST | `/api/catalog/sources/{id}/test` | 只抓取并解析不入库，返回状态码、条目数、耗时与样例条目，用于添加前验证 |
| POST | `/api/catalog/sources/{id}/sync` | 单独同步某个源 |

## 目录发布（对外提供 TorrentShopNX 目录源）

管理接口：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/publish` | 发布状态与配置：`enabled`、`public_base_url`、`languages`、令牌开关、每个语言的 `client_url`（完整可复制地址）、条目数、`published_at`、`etag`、`catalog_version` |
| PUT | `/api/publish/settings` | 修改发布配置：`enabled`、`public_base_url`、`languages`、`access_token_enabled`、`auto_publish`；开启令牌时可轮换令牌 |
| POST | `/api/publish/rebuild` | 立即按当前聚合结果重新生成发布文件（内容未变则不改 ETag） |
| GET | `/api/publish/preview/{lang}` | 返回发布文件前若干条的摘要与字段检查结果（验证客户端兼容性），不返回整包 |
| POST | `/api/publish/access-token/rotate` | 轮换访问令牌，旧令牌立即失效 |

公开接口（免登录，只读静态快照，与 TorrentShopNX 客户端兼容）：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET / HEAD | `/catalog/{lang}/{FileName}_catalog.json` | 目录整包，如 `/catalog/zh_hans/ZH_Hans_catalog.json`。支持 `If-None-Match` → 304；返回 `ETag`、`Last-Modified`、`Cache-Control: no-cache`、`Content-Type: application/json; charset=utf-8` |
| GET / HEAD | `/catalog/{lang}/catalog_diff.json` | 客户端自动派生的增量地址。结构与客户端 `applyCatalogDiff` 对齐：`deleted_topic_ids` + `added_or_updated`（含所有已发布语言 key，当前全量）；同样支持 ETag / 304 |
| GET / HEAD | `/c/{token}/{lang}/{FileName}_catalog.json` | 开启令牌前缀后的整包地址（同目录下 `catalog_diff.json` 同理由 `/c/{token}/{lang}/catalog_diff.json` 提供） |

- 令牌前缀关闭时 `/catalog/{lang}/...` 直接可用；开启后无令牌或令牌错误返回 404（不暴露存在性）。
- 请求的 `lang` 或文件名不存在返回 404 JSON。
- 目录源接口不返回管理端敏感头；响应不做 gzip 压缩（避免客户端 HTTP 实现兼容问题），由反代按需处理。

## 任务

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/tasks` | 任务列表：实时快照（状态、进度、下载/上传速率、已上传、分享率、peers、seeds、大小、保存路径、分享链接摘要） |
| POST | `/api/tasks` | `{game_id}` 或 `{magnet, title?}` 创建任务；已存在同 infohash 返回已有任务并标记 `duplicate: true` |
| GET | `/api/tasks/{id}` | 单个任务详情（含文件列表、trackers、peers 摘要） |
| POST | `/api/tasks/{id}/pause` | 暂停 |
| POST | `/api/tasks/{id}/resume` | 恢复 |
| POST | `/api/tasks/{id}/recheck` | 重新校验数据 |
| PATCH | `/api/tasks/{id}` | 修改 `download_limit`、`upload_limit`、`seeding`、`title` |
| DELETE | `/api/tasks/{id}?delete_data=false` | 移除任务，`delete_data=true` 同时删数据目录，连带撤销分享链接 |
| POST | `/api/tasks/import` | 导入已完成数据：`{path, magnet?}`。有 magnet 直接按 infohash 关联；无 magnet 时扫描目录内 `.torrent` 或按种子名匹配任务；默认校验后做种 |

## 分享

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/tasks/{id}/share` | 创建分享：`{expires_in_days?, max_downloads?, password?}` → 返回令牌与完整 URL |
| GET | `/api/shares` | 全部分享链接及下载次数、流量、状态 |
| DELETE | `/api/shares/{id}` | 撤销分享 |
| — | **公开** `GET /s/{token}` | 分享页 / 元数据：任务标题、文件列表与大小、状态；如需密码先返回验证入口 |
| — | **公开** `POST /s/{token}/verify` | 密码校验，成功后种 Cookie |
| — | **公开** `GET /s/{token}/{path}` | 下载文件：支持 `HEAD`、`Range`（206 / 416）、`If-Range`；流式输出，不落内存；限速生效；记录流量 |

分享下载的响应头：
- `Accept-Ranges: bytes`
- `Content-Disposition: attachment; filename*=UTF-8''<urlencoded>`
- `Content-Length` / `Content-Range`

## 系统与事件

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/system/stats` | 全局下载/上传速率、累计上传量、任务计数、磁盘剩余与数据目录占用、监听端口与连接状态 |
| GET / PUT | `/api/settings` | 读取 / 更新可热生效的设置（限速、并发、做种开关、目录同步间隔、分享默认项） |
| GET | `/healthz` | 存活与引擎就绪状态（不需要登录，仅返回最小信息） |
| WS | `/api/ws` | 服务端每 1 秒推送：任务快照列表、系统速率、目录同步进度与完成通知 |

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

## 静态资源与前端路由

- `/` 及前端路由（`/games`、`/tasks`、`/shares`、`/sources`、`/publish`、`/settings`）返回 SPA 入口。
- `/assets/*` 返回构建产物，带长缓存头。
- `/api/*`、`/catalog/*`、`/c/*`、`/s/*` 优先匹配，未命中返回 404 JSON，避免被 SPA 兜底。
- 前端目录浏览页使用 `/games`，把 `/catalog/*` 完整让给对外目录源接口，避免路由冲突。