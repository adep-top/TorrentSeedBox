# 21 权限矩阵盘点（§R / R1）

> 盘点时间：2026-12-25（对应版本 0.29.0，未发版）。盘点范围：`service/app/main.py` 内全部用户面 HTTP 路由；设备主动出站的自服务端点（`/api/devices/me/*`、`/api/devices/register`）走设备 token 鉴权，单列说明，不纳入用户三身份矩阵。

## 一、身份与错误码口径

系统用户面身份分三档（先读代码确认真实实现，本矩阵不沿用口述描述）：

| 身份 | 判定 | 未授权表现 |
| --- | --- | --- |
| 匿名 | 无任何网关签名头 / 会话凭据 | 受保护路由 `401`，错误码 `TSB_AUTH_MISSING` / `TSB_AUTH_BAD_SIGNATURE` / `TSB_AUTH_EXPIRED` 等 |
| 只读 | 已通过网关签名/会话，但邮箱不在管理员白名单 `admin_emails` | 读接口放行；写/危险写被兜底拦截 `403 TSB_FORBIDDEN_READONLY`；设备级写路径放行到路由端由 ACL 判 `TSB_FORBIDDEN_DEVICE` |
| 管理员 | 邮箱命中管理员白名单（默认含 `adep@foxmail.com`） | 读/写/危险写门禁放行；业务层参数/目标缺失仍可能返回 `400/404/409` |

鉴权双通道：adep 网关注入的 `X-Adep-Signature` / `X-Adep-User-Id` / `X-Adep-Email` / `X-Adep-Service` / `X-Adep-Ts` HMAC 头；独立部署模式另支持会话 Cookie。

## 二、路由分类口径

| 分类 | 定义 | 匿名期望 | 只读期望 | 管理员期望 |
| --- | --- | --- | --- | --- |
| 公开 | 健康检查、落地页/SPA、静态资源、公开 catalog 读、公开种子/票据下载，无需登录即可浏览 | 200 | 200 | 200 |
| 读 | 受保护 GET：设备/任务/库/系统状态等只读视图，只读账号可见 | 401 | 200 | 200 |
| 管理员读 | `_require_admin` 守卫的只读接口（健康面板、设备资产、设备配置/bundle/向导 conf、ACL、诊断包等），仅管理员可见 | 401 | 403 | 200 |
| 写 | 非危险的创建/更新/派发/配置类操作（任务、目录源、库上传/游戏、发布设置、维护预演/巡检、设备元数据、bundle 预览/创建、传输暂存、magnet、诊断包日志刷新等） | 401 | 403 | 2xx |
| 危险写 | 安装/卸载/删除/关机/重启/任务派发中的高危动作、Token 轮换与回滚、`remote.conf` 下发、builder/发布回滚、维护执行、传输清理/取消、bundle 取消等不可逆或高影响操作；服务端二次确认门禁缺 `confirmed=true` 一律 `400 TSB_CONFIRM_REQUIRED` | 401 | 403 | 2xx |
| 自助写 | 退出登录等身份自助动作，已登录只读账号亦可调用 | 401 | 200 | 200 |
| 设备自服务 | 设备 token 鉴权（心跳/崩溃上报/任务回报/传输回报/上传/文件），不属于用户三身份 | — | — | — |

**危险写判定原则**：不可逆、影响设备运行态或可删除正式数据的操作必须管理员 + 二次确认 + 审计落库；读接口对匿名/只读按公开口径放行；不为让表格好看收紧或放宽产品语义。

## 三、主表

> 单元格格式：`期望值 / 实测值`。实测在隔离临时库 + 本地 gateway 上由探测脚本对三身份分别发起真实请求取得；`2xx` 表示门禁放行后业务层可返回 `200/201/202/204` 或业务 `4xx/409`；`—` 表示该身份不适用或探测不解析二进制响应。目标缺失/参数校验导致的 `400/404/409` 均为门禁放行后的业务层结果，不计为门禁不一致。

| 方法 | 路径 | 分类 | 匿名 | 只读 | 管理员 | 结论 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| GET | `/healthz` | 公开 | 200 / 200 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/me` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/auth/login` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/auth/logout` | 自助写 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/tasks` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/tasks` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/tasks/import` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/tasks/import/batch` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/tasks/{task}` | 读 | 401 / 401 | 200 / 404 | 200 / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| PATCH | `/api/tasks/{task}` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/tasks/{task}/pause` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/tasks/{task}/resume` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/tasks/{task}/recheck` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| DELETE | `/api/tasks/{task}` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/tasks/{task}/share` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/shares` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| DELETE | `/api/shares/{share}` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/catalog/sources` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/catalog/sources` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| PUT | `/api/catalog/sources/{src}` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| DELETE | `/api/catalog/sources/{src}` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/catalog/sources/{src}/test` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/catalog/sources/{src}/sync` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/catalog/sync` | 写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| GET | `/api/media/image` | 公开 | 200 / 400 | 200 / 400 | 200 / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/media/custom/{file}` | 公开 | 200 / 404 | 200 / 404 | 200 / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| HEAD | `/media/custom/{file}` | 公开 | 200 / — | 200 / — | 200 / — | 一致 |  |
| GET | `/t/{btih}.torrent` | 公开 | 200 / 404 | 200 / 404 | 200 / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| HEAD | `/t/{btih}.torrent` | 公开 | 200 / — | 200 / — | 200 / — | 一致 |  |
| GET | `/api/catalog/games` | 公开 | 200 / 200 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/catalog/collections` | 公开 | 200 / 200 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/catalog/collections/refresh` | 写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| GET | `/api/catalog/games/{game}` | 公开 | 200 / 404 | 200 / 404 | 200 / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/library/browse` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/library/inspect` | 读 | 401 / 401 | 200 / 400 | 200 / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/library/uploads` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/library/uploads` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| PUT | `/api/library/uploads/{up}/chunk` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/library/uploads/{up}/complete` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| DELETE | `/api/library/uploads/{up}` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/library/games` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/library/games` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/library/games/{game}` | 读 | 401 / 401 | 200 / 404 | 200 / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| PUT | `/api/library/games/{game}` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| DELETE | `/api/library/games/{game}` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/library/games/{game}/images` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| DELETE | `/api/library/games/{game}/images` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/library/publish` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/library/jobs/{job}` | 读 | 401 / 401 | 200 / 404 | 200 / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/publish` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| PUT | `/api/publish/settings` | 写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| POST | `/api/publish/rebuild` | 写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| GET | `/api/publish/preview/{lang}` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/publish/releases` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/publish/releases/{release}/rollback` | 危险写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| POST | `/api/publish/access-token/rotate` | 危险写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| GET | `/api/settings` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| PUT | `/api/settings` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/settings/notify` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/settings/notify/test` | 写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| GET | `/api/system/stats` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/system/alerts` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/system/alerts/check` | 写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| GET | `/api/system/media-health` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/audit-logs` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/devices/me/heartbeat` | 设备自服务 | — / 401 | — / 401 | — / 401 | 一致 | 设备 token 鉴权，不属用户三身份 |
| POST | `/api/devices/me/crash` | 设备自服务 | — / 401 | — / 401 | — / 401 | 一致 | 设备 token 鉴权，不属用户三身份 |
| POST | `/api/devices/register` | 设备自服务 | — / 400 | — / 400 | — / 400 | 一致 | 设备 token 鉴权，不属用户三身份；目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/devices/me/tasks` | 设备自服务 | — / 401 | — / 401 | — / 401 | 一致 | 设备 token 鉴权，不属用户三身份 |
| POST | `/api/devices/me/tasks/{task}/report` | 设备自服务 | — / 401 | — / 401 | — / 401 | 一致 | 设备 token 鉴权，不属用户三身份 |
| GET | `/api/devices` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/devices/stats` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/devices/metrics` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/health-panel` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 200 | 一致 | 仅管理员可见 |
| GET | `/api/devices/alerts` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/devices/alerts/check` | 写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| GET | `/api/maintenance/status` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/media-auto-sync/status` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/maintenance/cleanup/preview` | 写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| POST | `/api/maintenance/cleanup/run` | 危险写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| POST | `/api/maintenance/inspect/check` | 写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| GET | `/api/backups/status` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 200 | 一致 | 仅管理员可见；备份状态/保留份数/下次预计 |
| POST | `/api/backups/run` | 危险写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 | 需 `confirmed=true`；审计 `backup.run`；不提供在线覆盖/恢复入口 |
| POST | `/api/backups/{name}/verify` | 写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 | 只读校验既有备份（integrity_check + 迁移数），不改库、不改文件、不删；审计 `backup.verify` |
| POST | `/api/devices` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| PATCH | `/api/devices/{dev}` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/token/rotate` | 危险写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| POST | `/api/devices/{dev}/token/rotate/revert` | 危险写 | 401 / 401 | 403 / 403 | 2xx / 200 | 一致 |  |
| GET | `/api/devices/{dev}/config` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 200 | 一致 | 仅管理员可见 |
| GET | `/api/devices/{dev}/bundle` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 200 | 一致 | 仅管理员可见 |
| GET | `/api/devices/onboarding/template` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/devices/{dev}/onboarding` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/devices/{dev}/onboarding/conf` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 200 | 一致 | 仅管理员可见 |
| DELETE | `/api/devices/{dev}` | 危险写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/device-assets` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 200 | 一致 | 仅管理员可见 |
| GET | `/api/device-assets/{file}` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 404 | 一致 | 仅管理员可见；目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/devices/{dev}/tasks` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/devices/{dev}/apps` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/devices/{dev}/apps/library` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/devices/{dev}/apps/export` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/devices/{dev}/activity` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| GET | `/api/devices/{dev}/diagnostic-pack` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 200 | 一致 | 仅管理员可见 |
| POST | `/api/devices/{dev}/diagnostic-pack/log-refresh` | 写 | 401 / 401 | 403 / 403 | 2xx / 202 | 一致 |  |
| GET | `/api/devices/{dev}/diagnostic-pack/log-refresh` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 200 | 一致 | 仅管理员可见 |
| POST | `/api/devices/{dev}/dispatch` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/tasks/{task}/retry` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/devices/me/transfers` | 设备自服务 | — / 401 | — / 401 | — / 401 | 一致 | 设备 token 鉴权，不属用户三身份 |
| POST | `/api/devices/me/transfers/{tr}/report` | 设备自服务 | — / 401 | — / 401 | — / 401 | 一致 | 设备 token 鉴权，不属用户三身份 |
| POST | `/api/devices/me/transfers/{tr}/upload` | 设备自服务 | — / 401 | — / 401 | — / 401 | 一致 | 设备 token 鉴权，不属用户三身份 |
| GET | `/api/devices/me/transfers/{tr}/file` | 设备自服务 | — / 401 | — / 401 | — / 401 | 一致 | 设备 token 鉴权，不属用户三身份 |
| GET | `/api/devices/{dev}/transfers` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/devices/{dev}/transfers` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| PUT | `/api/devices/{dev}/transfers/{tr}/staging` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/transfers/{tr}/stage/complete` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/transfers/clear-finished` | 危险写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/transfers/{tr}/cancel` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/devices/{dev}/transfers/{tr}/download` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 404 | 一致 | 仅管理员可见；目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/devices/{dev}/media-sync` | 读 | 401 / 401 | 200 / — | 200 / — | 一致 |  |
| POST | `/api/devices/{dev}/media-sync` | 写 | 401 / 401 | 403 / 403 | 2xx / 409 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/media-sync/cleanup` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/devices/{dev}/media-sync/items/{item}/download` | 读 | 401 / 401 | 200 / 404 | 200 / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/device-download-jobs` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 200 | 一致 | 仅管理员可见 |
| GET | `/api/device-download-jobs/{job}/timeline` | 读 | 401 / 401 | 200 / 404 | 200 / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/device-download-jobs/{job}/retry` | 写 | 401 / 401 | 403 / 404 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/magnet` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/devices/{dev}/bundles` | 读 | 401 / 401 | 200 / 200 | 200 / 200 | 一致 |  |
| POST | `/api/devices/{dev}/bundles/preview` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/bundles` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/devices/{dev}/bundles/{bundle}` | 读 | 401 / 401 | 200 / 404 | 200 / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/bundles/{bundle}/cancel` | 危险写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/bundles/{bundle}/retry` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/bundles/{bundle}/items/{item}/retry` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| POST | `/api/devices/{dev}/bundles/{bundle}/items/{item}/review` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/devices/{dev}/acl` | 管理员读 | 401 / 401 | 403 / 403 | 200 / 200 | 一致 | 仅管理员可见 |
| PUT | `/api/devices/{dev}/acl` | 写 | 401 / 401 | 403 / 403 | 2xx / 400 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| DELETE | `/api/devices/{dev}/acl/{entry}` | 写 | 401 / 401 | 403 / 403 | 2xx / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
| GET | `/api/device-downloads/{ticket}` | 公开 | 200 / 404 | 200 / 404 | 200 / 404 | 一致 | 目标缺失/参数校验，业务层 4xx（门禁已放行） |
### 公开静态 / SPA 路由补充

| 方法 | 路径 | 分类 | 匿名 | 只读 | 管理员 | 结论 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| GET | `/` | 公开 | 200 | 200 | 200 | 一致 | 落地页 / SPA |
| GET | `/login` | 公开 | 200 | 200 | 200 | 一致 | SPA 页面 |
| GET | `/games` | 公开 | 200 | 200 | 200 | 一致 | SPA 页面 |
| GET | `/tasks` | 公开 | 200 | 200 | 200 | 一致 | SPA 页面 |
| GET | `/shares` | 公开 | 200 | 200 | 200 | 一致 | SPA 页面 |
| GET | `/sources` | 公开 | 200 | 200 | 200 | 一致 | SPA 页面 |
| GET | `/publish` | 公开 | 200 | 200 | 200 | 一致 | SPA 页面 |
| GET | `/library` | 公开 | 200 | 200 | 200 | 一致 | SPA 页面 |
| GET | `/settings` | 公开 | 200 | 200 | 200 | 一致 | SPA 页面 |
| GET | `/devices` | 公开 | 200 | 200 | 200 | 一致 | SPA 页面 |
| GET | `/audit` | 公开 | 200 | 200 | 200 | 一致 | SPA 页面 |
| GET/HEAD | `/assets/{asset_path:path}` | 公开 | 200 | 200 | 200 | 一致 | 前端构建产物 |
| GET | `/s/{token}` | 公开 | 200 | 200 | 200 | 一致 | 公开分享落地页 |
| POST | `/s/{token}/verify` | 公开 | 200 | 200 | 200 | 一致 | 分享口令校验 |
| GET/HEAD | `/s/{token}/{raw_path:path}` | 公开 | 200 | 200 | 200 | 一致 | 分享资源流 |

## 四、发现的不一致

本轮盘点**未发现实现错误**，也**未发现历史断言与安全语义冲突**；所有用户面路由的门禁表现与第二节口径一致。以下为盘点中观察到的边界行为，逐条说明判断依据，均不构成需要改代码的安全缺陷：

1. **`POST /api/device-download-jobs/{job}/retry`（写，只读实测 `404 TSB_DOWNLOAD_JOB_NOT_FOUND` 而非 `403`）**
   - 判断依据：路由 `main.py:2347` 先 `svc.download_job_device_id(job_id)` 取归属设备，再 `_require_device_perm(..., INSTALL)`；目标缺失时设备标识为 `None`，可见性校验先返回 `404 TSB_DEVICE_NOT_FOUND`（IDOR 防护：不泄露任务是否存在）。`404` 与 `403` 同样阻断越权，安全语义未放宽，结论记 **一致**。
2. **`POST /api/auth/login`（网关模式实测管理员 `404 TSB_NOT_FOUND`，只读 `403`）**
   - 判断依据：`main.py:771` 在非 standalone（网关签名鉴权）模式下直接 `404` 关闭密码登录；只读账号的写兜底 `403 TSB_FORBIDDEN_READONLY` 发生在路由之前。登录入口在网关模式本就关闭，门禁不构成越权面，结论 **一致**。
3. **`GET /api/devices/{device_id}/media-sync`（读，探测脚本未取到 JSON 状态码）**
   - 判断依据：单独复跑该路由（管理员身份）返回 `200` 与正常状态体；探测脚本对该路径的响应体解析异常属脚本侧问题，非服务端缺陷。门禁为 `_require_device_view`，只读可见，结论 **一致**。
4. **`HEAD /media/custom/{file}`、`HEAD /t/{btih}.torrent`（公开，实测不解析 JSON）**
   - 判断依据：HEAD 响应无 JSON 错误体，探测脚本按 JSON 解析失败；该两类为公开种子/媒体资源流，匿名/只读/管理员均可访问，结论 **一致**。
5. **设备级写路径的 `403` 细分**：无任何 ACL 条目时只读账号记 `403 TSB_FORBIDDEN_READONLY`；已配置 ACL 但缺对应动作权限记 `403 TSB_FORBIDDEN_DEVICE`（`main.py:1583-1595`）。两者均为拒绝，门禁口径一致。

## 五、自动化覆盖

- **pytest（`service/tests/test_permission_matrix.py`，6 例）**：覆盖 `/api/device-assets`、`/onboarding/conf`、维护预演/执行/巡检、Token 轮换/回滚（含确认门禁与审计 `action/actor_email/actor_role/target`）、诊断包下载、设备任务重试的匿名 `401` / 只读 `403` / 管理员放行与审计落库。
- **三身份 e2e（`service/web/e2e/permission-matrix.mjs`）**：隔离临时库 + 本地 gateway，匿名/只读/管理员三类身份对读/写/危险写/公开路由打真实 HTTP 状态码并断言审计行；只读身份额外拦截页面写请求；失败截屏并写 `report.json`。
- 既有单测已覆盖：Token 轮换确认门禁/旧 token 失效/不落明文（`test_security_tokens.py`）、诊断包只读 `403`/ACL/脱敏（`test_diagnostic_pack.py`）、向导 conf 三身份+审计+脱敏（`test_onboarding.py`）、维护只读 `403`（`test_maintenance.py`）、任务重试确认门禁+审计（`test_devices.py`）、匿名平台写 `401` 广覆盖（`test_public_access.py`）。
