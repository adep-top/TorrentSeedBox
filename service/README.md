# TorrentSeedBox Service

Phase 1 业务线（1b）源码目录；部署在 adep Agent 托管的 NAS Volume（容器内数据根 `/var/lib/torrentseedbox`，宿主机 `/vol1/adep/volumes/<volume>`）。

当前进度：**S1 骨架与网关签名已完成并经真机联调验收（2026-12-19）**（FastAPI、配置加载、SQLite 初始化/迁移、Hub 网关签名校验、`/api/me`、`/healthz`、`X-Adep-Direct-Base` 短签名校验、独立分享页 HTML）。生产部署：Hub 项目 `torrentseedbox` → Service `torrentseedbox`（镜像 `adep/torrentseedbox:r2`，NAS `/vol1/adep/volumes/torrentseedbox-data`，宿主 18080 直连，`https://box.adep.top` 网关）。S2–S6 见 `../docs/07-roadmap.md`，下一步 M1 的 S4 最小 + S5 最小 + 最小页面。

## 目录

- `app/config.py`：环境变量 + `<data-root>/config/config.toml` 配置加载；`ADEP_GATEWAY_SECRET` 缺失/为空启动 fail loud。
- `app/auth.py`：Hub 网关签名（`/api/*`，HMAC-SHA256 + 时间窗）与直连基地址短签名（`X-Adep-Direct-*`，失败静默忽略）。
- `app/db.py` + `app/migrations/001_init.sql`：SQLite（WAL）初始化与迁移；业务表见 `../docs/04-data-model.md`。
- `app/web/share.py`：独立分享页 HTML（不依赖 SPA `/assets/*`；有效直连基地址时展示直连链接，否则回退 Hub 相对链接）。
- `app/main.py`：FastAPI 应用工厂 `create_app(settings)` 与 `app = create_app()`（uvicorn 入口）。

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

## 接口（S1）

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| GET | `/healthz` | 公开 | 存活检查：`{"status":"ok","service":"torrentseedbox","version":"0.1.0"}` |
| GET | `/api/me` | Hub 网关签名 | 返回网关注入身份 `{authenticated,user_id,email,service,permissions}` |
| GET | `/s/{token}` | 公开 | 独立分享页 HTML；校验 `X-Adep-Direct-Base`/`-Ts`/`-Signature` 短签名（失败回退相对链接） |
| GET | `/` | 公开 | S1 占位页 |

- `/api/*` 全部经 Hub 网关签名校验：`METHOD\nPATH\nX-Adep-User-Id\nX-Adep-Ts` 的 HMAC-SHA256 与 `X-Adep-Signature` 一致，且 `X-Adep-Ts` 在 ±`gateway_max_skew_sec` 内；签名路径为 origin-form `pathname + search`；缺失/伪造/过期返回 `401 {"error":{"code":"...","message":"..."}}`。
- 直连基地址短签名使用同一密钥：`HMAC-SHA256(secret, "direct-base\n" + base + "\n" + ts)`；失败或缺失时静默忽略，页面用相对链接。直连 18080（无网关头）不会信任客户端伪造头。
- 错误统一信封 `{"error":{"code":"...","message":"..."}}`；未知路由 404 JSON，``/api``、`/catalog`、`/c`、`/s` 不做 SPA 兜底（S6 静态资源 `/assets/*` 后续接入）。

## 本地验证

```bash
cd service
python -m pytest
# 或：uv venv && uv pip install -e '.[dev]' && .venv/bin/pytest
ADEP_GATEWAY_SECRET=dev-secret-0123456789 TSB_DATA_ROOT=/tmp/tsb-dev \
  uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8080 --workers 1
```

## 构建

构建上下文为 `service/`，由 Hub `POST /api/v1/projects/:projectId/builds`（`imageRef=adep/torrentseedbox:rN`）经 Agent 构建流构建；D9 结论：基础镜像 `python:3.11-slim-bookworm`、pip 固定清华源（已在 Dockerfile 设置）；前端 builder（`oven/bun:1.3.14-alpine`）在 S6 接入。

- **构建权限注意（2026-12-19 实测）**：Agent classic builder 下构建上下文目录可能以 0700 进入镜像，Dockerfile 必须在 `COPY` 后对非 root 用户目录显式 `chmod -R a+rX`（已对 `/app/app` 处理；否则 uid 10001 运行时报 `PermissionError`）。
- **部署声明**：`ports` 同时声明 `http`（8080、protocol `http`、`exposure=hub_http`，供 `box.adep.top` 网关）与 `direct`（8080、protocol `http`、`exposure=ipv6_direct`、`publicPort=18080`，供 IPv6 直连）；`volumes` 挂载 `/var/lib/torrentseedbox`；`secretRefs: ["ADEP_GATEWAY_SECRET"]`；`healthcheck: {httpGet: "/healthz", intervalSec: 5}`。
