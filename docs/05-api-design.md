# 05 接口设计

## 约定

- 前缀：管理接口 `/api`，公开分享 `/s`，健康检查 `/healthz`。
- 管理接口使用登录后的 HttpOnly Session Cookie；写操作校验 CSRF 令牌（`X-CSRF-Token` 或同源头）。未登录返回 401。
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
| POST | `/api/catalog/sync` | 立即同步所有启用的目录源，返回任务结果 |
| GET | `/api/catalog/sources` | 列出目录源与同步状态、最后同步时间 |
| POST / PUT / DELETE | `/api/catalog/sources[/{id}]` | 管理目录源（新增本地文件或 URL、启停） |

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

- `/` 及前端路由（`/catalog`、`/tasks`、`/shares`、`/settings`）返回 SPA 入口。
- `/assets/*` 返回构建产物，带长缓存头。
- `/api/*`、`/s/*` 优先匹配，未命中返回 404 JSON，避免被 SPA 兜底。