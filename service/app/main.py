"""FastAPI 入口：任务、分享、目录聚合/发布、SPA 托管与鉴权中间件。

鉴权双模式（见 `app/config.py`）：
- `gateway`：adep 平台部署，校验 Hub 网关注入的 `X-Adep-*` HMAC 身份签名（`ADEP_GATEWAY_SECRET`）；
- `standalone`：独立部署，内置管理员密码登录（`POST /api/auth/login`）并下发 `tsb_session` Cookie。

uvicorn 以工厂方式启动（`app.main:create_app --factory`）：鉴权配置缺失时在 `create_app()` 阶段
fail loud（进程退出非 0），不会接受任何请求。导入模块本身无环境依赖，便于单测。
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, diag_log_cache, ratelimit
from .acl import (
    ACTION_PERMISSION,
    DANGER,
    INSTALL,
    TRANSFER,
    VIEW,
    AclService,
    actor_from_identity,
)
from .alerts import AlertService
from .audit import list_audit_logs, record_event, record_request, should_skip_audit
from .auth import (
    SESSION_COOKIE_NAME,
    GatewayIdentity,
    HubSignoutError,
    HubSignoutResult,
    create_session_token,
    hub_session_cookie_header,
    request_hub_signout,
    verify_direct_base,
    verify_gateway_request,
    verify_session_token,
)
from .backups import BackupService
from .bundles import BundleService
from .catalog import CatalogService
from .config import ConfigError, Settings, load_settings
from .db import connect, initialize_database
from .devices import _INTERNAL_ACTIONS, DeviceService
from .diagnostic_pack import build_pack, build_zip
from .engine import TorrentEngine, create_engine
from .errors import ApiError
from .library import (
    MAX_CHUNK_BYTES,
    MAX_CUSTOM_SIZE_BYTES,
    LibraryService,
)
from .maintenance import MaintenanceService
from .media import MediaError, MediaProxy
from .media_auto_sync import MediaAutoSyncService
from .media_sync import MediaSyncService
from .notifications import NotificationService
from .observability import ObservabilityService
from .onboarding import render_conf_template, self_check, wizard_template
from .passwords import verify_password
from .publish import PublishService
from .settings import SettingsService
from .shares import ShareService, share_cookie_name
from .tasks import TaskService
from .web.share import (
    render_landing_page,
    render_share_page,
    render_share_password_form,
)

_SHARE_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_CHUNK_SIZE = 64 * 1024
_SCHEDULER_TICK_SEC = 60
_catalog_scheduler_logger = logging.getLogger("tsb.catalog.scheduler")
_ACCESS_TOKEN_PATH_RE = re.compile(r"(/(?:c|s)/)[^/\s\"'?]+")


class _RedactTokenFilter(logging.Filter):
    """访问日志脱敏：将 /c/{token}/... 与 /s/{token}/... 的令牌段替换为 <redacted>。"""

    def filter(self, record: logging.LogRecord) -> bool:
        def scrub(value: Any) -> Any:
            if isinstance(value, str):
                return _ACCESS_TOKEN_PATH_RE.sub(r"\1<redacted>", value)
            return value

        if isinstance(record.args, tuple):
            record.args = tuple(scrub(item) for item in record.args)
        elif isinstance(record.args, dict):
            record.args = {key: scrub(value) for key, value in record.args.items()}
        elif isinstance(record.msg, str):
            record.msg = scrub(record.msg)
        return True


def _install_access_log_redactor() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, _RedactTokenFilter) for item in access_logger.filters):
        access_logger.addFilter(_RedactTokenFilter())


_collections_refresh_lock = threading.Lock()
_collections_refresh_thread: threading.Thread | None = None

# G1：诊断包日志后台刷新线程注册表（device_id -> Thread）；守护线程，异常不拖垮进程。
_diag_log_refresh_lock = threading.Lock()
_diag_log_refresh_threads: dict[str, threading.Thread] = {}


def _kick_diag_log_refresh(svc: DeviceService, device_id: str) -> None:
    """后台守护线程跑只读 LS→GET 抓取并沉淀脱敏缓存；在途线程 / pending 状态去重，不重复起。

    非阻塞：仅起守护线程后返回；刷新异常不影响主流程。预热链路直接复用
    ``refresh_diag_log_cache``，不在本函数内递归二次预热。
    """
    with _diag_log_refresh_lock:
        existing = _diag_log_refresh_threads.get(device_id)
        if existing is not None and existing.is_alive():
            return
        if diag_log_cache.is_pending(device_id):
            return
        diag_log_cache.mark_pending(device_id)

        def _run() -> None:
            try:
                svc.refresh_diag_log_cache(device_id)
            except Exception:  # noqa: BLE001 - 后台刷新异常不得影响主流程
                _catalog_scheduler_logger.exception("diag log refresh failed")
                diag_log_cache.store_failure(device_id, "refresh_error", "后台日志刷新异常。")
            finally:
                with _diag_log_refresh_lock:
                    _diag_log_refresh_threads.pop(device_id, None)

        thread = threading.Thread(target=_run, name=f"tsb-diag-log-{device_id}", daemon=True)
        _diag_log_refresh_threads[device_id] = thread
        thread.start()


def _kick_collections_refresh(catalog_service: CatalogService) -> None:
    """后台守护线程按 TTL 刷新合集合集（不阻塞事件循环，也不阻塞进程退出）。"""
    global _collections_refresh_thread
    with _collections_refresh_lock:
        if _collections_refresh_thread is not None and _collections_refresh_thread.is_alive():
            return

        def _run() -> None:
            try:
                catalog_service.refresh_collections_if_due()
            except Exception:  # noqa: BLE001
                _catalog_scheduler_logger.exception("collections refresh failed")

        thread = threading.Thread(target=_run, name="tsb-collections-refresh", daemon=True)
        _collections_refresh_thread = thread
        thread.start()


async def _catalog_scheduler_loop(
    catalog_service: CatalogService, publish_service: PublishService
) -> None:
    """后台定时同步（启动时一次 + 每 60s 检查到期源），仅真实服务进程启用（单测注入 engine 时跳过）。"""
    try:
        await asyncio.to_thread(catalog_service.startup_collections)
    except Exception:
        _catalog_scheduler_logger.exception("collections startup failed")
    while True:
        try:
            _results, aggregate = await asyncio.to_thread(catalog_service.sync_due_sources)
            _kick_collections_refresh(catalog_service)
            if aggregate and aggregate.get("changed"):
                await asyncio.to_thread(publish_service.maybe_auto_publish)
        except asyncio.CancelledError:
            raise
        except Exception:
            _catalog_scheduler_logger.exception("catalog scheduler tick failed")
        await asyncio.sleep(_SCHEDULER_TICK_SEC)


async def _device_jobs_loop(
    devices: DeviceService,
    bundles: BundleService,
    observability: ObservabilityService,
    maintenance: MaintenanceService,
    media_sync: MediaSyncService,
    auto_sync: MediaAutoSyncService,
    backups: BackupService,
) -> None:
    """设备远程任务循环：推进磁力下载 -> 生成安装任务，同步设备任务终态，并评估设备告警。"""
    while True:
        try:
            await asyncio.to_thread(devices.sync_download_jobs)
            await asyncio.to_thread(bundles.sync_bundles)
            await asyncio.to_thread(devices.automation_maintenance)
            await asyncio.to_thread(observability.evaluate_alerts)
            await asyncio.to_thread(maintenance.run_scheduled)
            await asyncio.to_thread(backups.run_scheduled)
            await asyncio.to_thread(media_sync.advance_all)
            await asyncio.to_thread(auto_sync.run_scheduled)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _catalog_scheduler_logger.exception("device jobs tick failed")
        await asyncio.sleep(5)


async def _ops_scheduler_loop(tasks: TaskService, alerts: AlertService) -> None:
    """后台运维循环：任务自愈/队列仲裁/低空间保护 + 告警评估与飞书通知。"""
    while True:
        try:
            await asyncio.to_thread(tasks.maintenance)
        except asyncio.CancelledError:
            raise
        except Exception:
            _catalog_scheduler_logger.exception("task maintenance tick failed")
        try:
            await asyncio.to_thread(alerts.evaluate)
        except asyncio.CancelledError:
            raise
        except Exception:
            _catalog_scheduler_logger.exception("alert evaluation tick failed")
        await asyncio.sleep(_SCHEDULER_TICK_SEC)


def origin_form_target(scope: dict) -> str:
    """从 ASGI scope 还原网关签名的 origin-form 目标：`raw pathname + search`（含 query）。"""
    raw_path = scope.get("raw_path")
    if isinstance(raw_path, (bytes, bytearray)) and raw_path:
        path = bytes(raw_path).decode("latin-1")
    else:
        path = str(scope.get("path") or "/")
    raw_query = scope.get("query_string") or b""
    if isinstance(raw_query, (bytes, bytearray)) and raw_query:
        return f"{path}?{bytes(raw_query).decode('latin-1')}"
    return path


def _is_protected_api_path(path: str) -> bool:
    return path == "/api" or path.startswith("/api/")


def _safe_next_path(raw: Any) -> str:
    """退出/切换账号后回跳的站内路径：仅接受单斜杠开头的相对路径，其余回落 `/games`。"""
    if not isinstance(raw, str):
        return "/games"
    value = raw.strip()
    if (
        not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(ch) < 0x20 for ch in value)
        or len(value) > 512
    ):
        return "/games"
    if value == "/login" or value.startswith("/login?"):
        return "/games"
    return value


_auth_logger = logging.getLogger("tsb.auth")


# 访客匿名可读的目录接口（只读 GET/HEAD）：与 Hub 网关公开白名单保持一致；
# 无网关签名头时按匿名访客处理，其余 /api/* 仍必须携带有效网关身份签名。
_PUBLIC_CATALOG_READ_RE = re.compile(r"^/api/catalog/games(?:/\d+)?$")
_PUBLIC_CATALOG_READ_PATHS = frozenset(
    {"/api/catalog/collections", "/api/media/image", "/api/wechat-funnel"}
)
_DEVICE_DOWNLOAD_RE = re.compile(r"^/api/device-downloads/[A-Za-z0-9_-]{16,128}$")
_GATEWAY_IDENTITY_HEADERS = (
    "X-Adep-User-Id",
    "X-Adep-Email",
    "X-Adep-Service",
    "X-Adep-Ts",
    "X-Adep-Signature",
)
_TASK_VIEW_FIELDS = ("has_task", "task_id", "task_state")
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _is_write_method(method: str) -> bool:
    return method.upper() in _WRITE_METHODS


_DEVICE_SELF_PATHS = frozenset({
    "/api/devices/register",
    "/api/devices/me/tasks",
    "/api/devices/me/heartbeat",
    "/api/devices/me/crash",
    "/api/devices/me/transfers",
})
_DEVICE_SELF_TRANSFER_RE = re.compile(
    r"/api/devices/me/transfers/(\d+)/(report|upload|file)"
)


def _is_device_self_path(method: str, path: str) -> bool:
    """设备主动出站的自服务端点：独立设备 token 鉴权，不走用户会话/网关签名。"""
    if path in _DEVICE_SELF_PATHS:
        return True
    report = re.fullmatch(r"/api/devices/me/tasks/\d+/report", path)
    if report and method.upper() == "POST":
        return True
    transfer = _DEVICE_SELF_TRANSFER_RE.fullmatch(path)
    if not transfer:
        return False
    action = transfer.group(2)
    return method.upper() == ("GET" if action == "file" else "POST")


# 设备级 ACL 写路径：非管理员被授予对应权限后可调用；其余写路径仍仅管理员/只读拦截。
_DEVICE_ACL_WRITE_PATTERNS = [
    re.compile(r"^/api/devices/[^/]+/dispatch$"),
    re.compile(r"^/api/devices/[^/]+/tasks/[^/]+/retry$"),
    re.compile(r"^/api/devices/[^/]+/transfers$"),
    re.compile(r"^/api/devices/[^/]+/transfers/[^/]+/staging$"),
    re.compile(r"^/api/devices/[^/]+/transfers/[^/]+/stage/complete$"),
    re.compile(r"^/api/devices/[^/]+/transfers/clear-finished$"),
    re.compile(r"^/api/devices/[^/]+/transfers/[^/]+/cancel$"),
    re.compile(r"^/api/device-download-jobs/[^/]+/retry$"),
    re.compile(r"^/api/devices/[^/]+/magnet$"),
    re.compile(r"^/api/devices/[^/]+/bundles/preview$"),
    re.compile(r"^/api/devices/[^/]+/bundles$"),
    re.compile(r"^/api/devices/[^/]+/bundles/[^/]+/cancel$"),
    re.compile(r"^/api/devices/[^/]+/bundles/[^/]+/retry$"),
    re.compile(r"^/api/devices/[^/]+/bundles/[^/]+/items/[^/]+/retry$"),
    re.compile(r"^/api/devices/[^/]+/bundles/[^/]+/items/[^/]+/review$"),
]


def _is_device_acl_write_path(path: str) -> bool:
    return any(p.fullmatch(path) for p in _DEVICE_ACL_WRITE_PATTERNS)


def _is_public_api_read(method: str, path: str) -> bool:
    if method.upper() not in ("GET", "HEAD"):
        return False
    return (
        path in _PUBLIC_CATALOG_READ_PATHS
        or bool(_PUBLIC_CATALOG_READ_RE.fullmatch(path))
        or bool(_DEVICE_DOWNLOAD_RE.fullmatch(path))
    )


def _is_anonymous_request(request: Request) -> bool:
    return getattr(request.state, "identity", None) is None


def _strip_task_fields(views: list[Any]) -> None:
    """匿名访客响应移除任务归属字段（has_task/task_id/task_state），避免泄露任务列表信息。"""
    for view in views:
        if isinstance(view, dict):
            for key in _TASK_VIEW_FIELDS:
                view.pop(key, None)


def _error_response(
    status: int, code: str, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message}},
        headers=headers,
    )


def _build_info() -> dict[str, str]:
    """镜像构建信息：来自 ``TSB_BUILD_*`` 环境变量（Dockerfile ARG 注入），缺省给 dev/unknown。"""
    return {
        "ref": os.environ.get("TSB_BUILD_REF", "").strip() or "dev",
        "commit": os.environ.get("TSB_BUILD_COMMIT", "").strip() or "unknown",
        "time": os.environ.get("TSB_BUILD_TIME", "").strip() or "unknown",
    }


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception as cause:
        raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为合法 JSON") from cause
    if not isinstance(payload, dict):
        raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为 JSON 对象")
    return payload


async def _optional_json_body(request: Request) -> dict[str, Any]:
    """容忍空请求体的 JSON 解析；DELETE/确认类操作可能不带 body。"""
    raw = await request.body()
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except Exception as cause:
        raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为合法 JSON") from cause
    return payload if isinstance(payload, dict) else {}


async def _require_confirmed(request: Request) -> dict[str, Any]:
    """危险/删除操作服务端二次确认门禁；缺 `confirmed=true` 一律 400，不信任前端。"""
    payload = await _optional_json_body(request)
    if not bool(payload.get("confirmed", False)):
        raise ApiError(400, "TSB_CONFIRM_REQUIRED", "该操作需二次确认（confirmed=true）")
    return payload


async def _read_limited_body(
    request: Request, limit: int, code: str, message: str
) -> bytes:
    """读取原始请求体并限制大小（上传分片/图片），避免一次性读入超大请求。"""
    raw_length = request.headers.get("content-length")
    if raw_length:
        try:
            if int(raw_length) > limit:
                raise ApiError(413, code, message)
        except ValueError:
            pass
    body = await request.body()
    if len(body) > limit:
        raise ApiError(413, code, message)
    return body


def create_app(settings: Settings | None = None, *, engine: TorrentEngine | None = None) -> FastAPI:
    """创建应用；未传 settings 时从环境变量/配置文件加载（缺 secret 抛 ConfigError）。"""
    resolved = settings if settings is not None else load_settings()
    if resolved.auth_mode == "gateway" and not resolved.gateway_secret:
        raise ConfigError("gateway 模式缺少网关共享密钥（ADEP_GATEWAY_SECRET / TSB_GATEWAY_SECRET）")
    if resolved.auth_mode == "standalone" and (
        not resolved.admin_password_hash or not resolved.session_secret
    ):
        raise ConfigError("standalone 模式缺少管理员密码或会话密钥配置")
    if resolved.auth_mode not in ("gateway", "standalone"):
        raise ConfigError(f"不支持的鉴权模式：{resolved.auth_mode!r}")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        initialize_database(resolved)
        # D48：限流计数挂到同一 Volume app.db（共享窗口）；未 configure 时 ratelimit 内存兜底。
        ratelimit.configure(resolved.db_path)
        active_engine: TorrentEngine = engine if engine is not None else create_engine(resolved)
        task_service = TaskService(resolved, active_engine)
        share_service = ShareService(resolved, task_service)
        catalog_service = CatalogService(resolved)
        publish_service = PublishService(resolved)
        media_proxy = MediaProxy(resolved)
        alert_service = AlertService(
            resolved,
            task_service,
            active_engine,
            media=media_proxy,
            catalog=catalog_service,
            publish=publish_service,
        )
        settings_service = SettingsService(resolved, active_engine, tasks=task_service)
        library_service = LibraryService(
            resolved, task_service, catalog_service, publish_service
        )
        app.state.engine = active_engine
        app.state.tasks = task_service
        app.state.shares = share_service
        app.state.catalog = catalog_service
        app.state.publish = publish_service
        app.state.media = media_proxy
        app.state.settings_service = settings_service
        app.state.alerts = alert_service
        app.state.library = library_service
        notify_service = NotificationService(resolved)
        app.state.notify = notify_service
        app.state.devices = DeviceService(resolved, tasks=task_service, notifier=notify_service)
        app.state.acl = AclService(resolved)
        app.state.observability = ObservabilityService(resolved, notifier=notify_service)
        app.state.maintenance = MaintenanceService(resolved, notifier=notify_service)
        app.state.backups = BackupService(resolved, notifier=notify_service)
        app.state.media_sync = MediaSyncService(resolved, devices=app.state.devices, notifier=notify_service)
        app.state.media_auto_sync = MediaAutoSyncService(
            resolved,
            devices=app.state.devices,
            media_sync=app.state.media_sync,
            notifier=notify_service,
        )
        app.state.bundles = BundleService(
            resolved, tasks=task_service, devices=app.state.devices, notifier=notify_service
        )
        # 一次性回刷：r61 之前已终态任务行遗留的明文票据 URL / 命令脱敏（幂等）
        app.state.devices.redact_legacy_terminal_tasks()
        task_service.restore_on_startup()
        scheduler_task: asyncio.Task[None] | None = None
        ops_task: asyncio.Task[None] | None = None
        device_jobs_task: asyncio.Task[None] | None = None
        if engine is None:
            scheduler_task = asyncio.create_task(
                _catalog_scheduler_loop(catalog_service, publish_service)
            )
            ops_task = asyncio.create_task(_ops_scheduler_loop(task_service, alert_service))
            device_jobs_task = asyncio.create_task(
                _device_jobs_loop(
                    app.state.devices,
                    app.state.bundles,
                    app.state.observability,
                    app.state.maintenance,
                    app.state.media_sync,
                    app.state.media_auto_sync,
                    app.state.backups,
                )
            )
        try:
            yield
        finally:
            for pending in (scheduler_task, ops_task, device_jobs_task):
                if pending is not None:
                    pending.cancel()
                    try:
                        await pending
                    except asyncio.CancelledError:
                        pass
            try:
                active_engine.close()
            except Exception:
                pass

    _install_access_log_redactor()
    app = FastAPI(title="TorrentSeedBox", version=__version__, lifespan=lifespan)
    app.state.settings = resolved

    standalone = resolved.auth_mode == "standalone"
    login_failures: dict[str, list[float]] = {}
    login_failures_lock = threading.Lock()
    login_window_sec = 300.0
    login_max_failures = 10

    def _client_key(request: Request) -> str:
        forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        return forwarded or (request.client.host if request.client else "unknown")

    def _recent_login_failures(key: str, now: float) -> list[float]:
        with login_failures_lock:
            entries = [ts for ts in login_failures.get(key, []) if now - ts < login_window_sec]
            if entries:
                login_failures[key] = entries
            else:
                login_failures.pop(key, None)
            return entries

    def _record_login_failure(key: str, now: float) -> None:
        with login_failures_lock:
            entries = [ts for ts in login_failures.get(key, []) if now - ts < login_window_sec]
            entries.append(now)
            login_failures[key] = entries

    def _clear_login_failures(key: str) -> None:
        with login_failures_lock:
            login_failures.pop(key, None)

    def _session_identity(request: Request) -> GatewayIdentity | None:
        token = request.cookies.get(SESSION_COOKIE_NAME)
        subject = verify_session_token(token, resolved.session_secret)
        if subject is None:
            return None
        return GatewayIdentity(user_id=subject, email="admin", service="torrentseedbox")

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
        path = request.url.path
        if _is_protected_api_path(path):
            if _is_device_self_path(request.method, path):
                # 设备自服务：独立 token 在路由内校验，不套用用户会话/网关身份
                request.state.identity = None
                request.state.is_admin = False
                return await call_next(request)
            request.state.auth_mode = resolved.auth_mode
            if standalone:
                identity = _session_identity(request)
                request.state.identity = identity
                # 独立部署：密码登录身份即管理员，具备全部写权限
                request.state.is_admin = identity is not None
                is_auth_endpoint = path in ("/api/auth/login", "/api/auth/logout")
                is_me = path == "/api/me" and request.method in ("GET", "HEAD")
                public_read = _is_public_api_read(request.method, path)
                if identity is None and not (is_auth_endpoint or is_me or public_read):
                    return _error_response(
                        401, "TSB_AUTH_MISSING", "未登录：请先登录管理端"
                    )
            else:
                public_read = _is_public_api_read(request.method, path)
                has_identity_headers = any(
                    header in request.headers for header in _GATEWAY_IDENTITY_HEADERS
                )
                if public_read and not has_identity_headers:
                    # 访客匿名只读：不注入身份，下游按匿名视角裁剪响应
                    request.state.identity = None
                    request.state.is_admin = False
                else:
                    try:
                        identity = verify_gateway_request(
                            method=request.method,
                            path_with_query=origin_form_target(request.scope),
                            headers=request.headers,
                            secret=resolved.gateway_secret,
                            max_skew_sec=resolved.gateway_max_skew_sec,
                        )
                    except ApiError as exc:
                        return _error_response(
                            exc.status, exc.code, exc.message, exc.headers or None
                        )
                    request.state.identity = identity
                    # 网关模式：仅管理员白名单邮箱可写，其余已登录账号只读
                    request.state.is_admin = resolved.is_admin_email(identity.email)

            # E5 ACL：解析身份对应的授权设备集合；无条目为 None（语义=不限制，沿用现状）
            acl_identity = getattr(request.state, "identity", None)
            request.state.acl_actor = actor_from_identity(acl_identity)
            request.state.acl_allowed = (
                app.state.acl.allowed_device_ids(request.state.acl_actor)
                if acl_identity is not None
                else None
            )

            # 只读账号的写操作兜底拦截（读接口与匿名访客不拦截；自助退出登录放行）。
            # 设备级 ACL 写路径放行到路由端，由 `_require_device_perm` 按动作权限强制校验；
            # 其余非管理员写仍按只读拦截，Token 重置/设备增删/ACL 管理/平台记录写仅管理员。
            is_self_logout = path == "/api/auth/logout" and request.method.upper() == "POST"
            if (
                _is_write_method(request.method)
                and getattr(request.state, "identity", None) is not None
                and not request.state.is_admin
                and not is_self_logout
                and not _is_device_acl_write_path(path)
            ):
                return _error_response(
                    403, "TSB_FORBIDDEN_READONLY", "当前账号为只读，仅管理员可执行写操作"
                )
        return await call_next(request)

    async def _record_audit(request: Request, method: str, path: str, status_code: int) -> None:
        identity = getattr(request.state, "identity", None)
        if identity is None:
            actor_email = actor_user_id = ""
            actor_role = "guest"
        else:
            actor_email = str(identity.email or "")
            actor_user_id = str(identity.user_id or "")
            actor_role = "admin" if getattr(request.state, "is_admin", False) else "readonly"
        await asyncio.to_thread(
            record_request,
            resolved.db_path,
            method=method,
            path=path,
            status_code=status_code,
            actor_email=actor_email,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )

    # 审计中间件注册在鉴权之后（更外层）：既能记录成功写操作，也能记录只读写请求被 403 拒绝。
    @app.middleware("http")
    async def audit_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
        path = request.url.path
        method = request.method.upper()
        if (
            not _is_protected_api_path(path)
            or not _is_write_method(method)
            or should_skip_audit(method, path)
            or _is_device_self_path(method, path)
        ):
            return await call_next(request)
        try:
            response = await call_next(request)
        except Exception:
            await _record_audit(request, method, path, 500)
            raise
        await _record_audit(request, method, path, int(response.status_code))
        return response

    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content=exc.payload(),
            headers=exc.headers or None,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "TSB_NOT_FOUND" if exc.status_code == 404 else "TSB_HTTP_ERROR"
        message = str(exc.detail) if exc.detail not in (None, "") else "请求失败"
        return _error_response(exc.status_code, code, message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return _error_response(422, "TSB_INVALID_REQUEST", "请求参数校验失败")

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        conn = connect(resolved.db_path)
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        build = _build_info()
        return {
            "status": "ok",
            "service": "torrentseedbox",
            "version": __version__,
            "build": {"ref": build["ref"], "commit": build["commit"], "time": build["time"]},
        }

    @app.get("/api/me")
    def api_me(request: Request) -> dict[str, object]:
        identity = getattr(request.state, "identity", None)
        if identity is None:
            if standalone:
                return {"authenticated": False, "auth_mode": "standalone"}
            # 中间件应已拦截；防御性兜底，避免内部调用绕过时泄露默认身份
            raise ApiError(401, "TSB_AUTH_MISSING", "缺少 Hub 网关身份签名头（X-Adep-*）")
        is_admin = bool(getattr(request.state, "is_admin", False))
        if standalone:
            return {
                "authenticated": True,
                "auth_mode": "standalone",
                "user_id": identity.user_id,
                "email": identity.email,
                "name": "管理员",
                "service": identity.service,
                "permissions": {"can_write": True, "role": "admin", "all_devices": True, "devices": {}},
            }
        acl = request.app.state.acl
        actor = actor_from_identity(identity)
        if is_admin:
            permissions: dict[str, Any] = {
                "can_write": True,
                "role": "admin",
                "all_devices": True,
                "devices": {},
            }
        else:
            allowed = acl.allowed_device_ids(actor)
            devices = {dev: acl.permissions_for(actor, dev) for dev in sorted(allowed or set())}
            write_perms = {TRANSFER, INSTALL, DANGER}
            has_write = any(any(p in write_perms for p in perms) for perms in devices.values())
            permissions = {
                "can_write": has_write,
                "role": "device" if devices else "readonly",
                "all_devices": False,
                "acl_configured": allowed is not None,
                "devices": devices,
            }
        return {
            "authenticated": True,
            "auth_mode": "gateway",
            "user_id": identity.user_id,
            "email": identity.email,
            "service": identity.service,
            "hub_url": resolved.auth_hub_base_url,
            "permissions": permissions,
        }

    @app.get("/api/wechat-funnel")
    def api_wechat_funnel() -> dict[str, object]:
        """服务号引流：代理 Hub 的 follow-gate status（匿名公开端点），取服务号名称 / 二维码图。

        Hub 不可达 / 未配置 / follow-gate 未启用时回 ok=false，前端回落内置占位二维码 +
        关键字指引；关键字「tsb」的自动回复由 Hub 公众号回调承担（WECHAT_MP_TSB_REAL_URL）。
        """
        fallback: dict[str, object] = {
            "ok": False,
            "keyword": "tsb",
            "serviceName": None,
            "qrImageUrl": None,
        }
        base = resolved.auth_hub_base_url
        if not base:
            return fallback
        try:
            request = urllib.request.Request(
                f"{base}/api/v1/wechat/follow-gate/status",
                headers={"Accept": "application/json", "Origin": base},
            )
            with urllib.request.urlopen(request, timeout=5.0) as response:  # noqa: S310
                body: object = json.loads(response.read(65536).decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, OSError, TimeoutError, ValueError):
            return fallback
        status = body.get("status") if isinstance(body, dict) else None
        if not isinstance(status, dict):
            return fallback
        qr = status.get("qr")
        return {
            "ok": True,
            "keyword": "tsb",
            "serviceName": status.get("serviceName"),
            "qrImageUrl": qr.get("imageUrl") if isinstance(qr, dict) else None,
            "hint": status.get("hint"),
        }

    @app.post("/api/auth/login")
    async def api_auth_login(request: Request) -> JSONResponse:
        if not standalone:
            raise ApiError(404, "TSB_NOT_FOUND", "当前为网关签名鉴权模式，不支持密码登录")
        client_key = _client_key(request)
        ratelimit.enforce("auth.login", client_key)
        now = time.time()
        if len(_recent_login_failures(client_key, now)) >= login_max_failures:
            raise ApiError(429, "TSB_AUTH_RATE_LIMITED", "登录失败次数过多，请稍后再试")
        payload = await _json_body(request)
        password = payload.get("password")
        if not isinstance(password, str) or not verify_password(
            password, resolved.admin_password_hash
        ):
            _record_login_failure(client_key, now)
            raise ApiError(401, "TSB_AUTH_INVALID_CREDENTIALS", "密码不正确")
        _clear_login_failures(client_key)
        token = create_session_token(
            resolved.session_secret, subject="admin", ttl_sec=resolved.session_ttl_sec
        )
        response = JSONResponse(
            {
                "authenticated": True,
                "user_id": "admin",
                "name": "管理员",
                "service": "torrentseedbox",
            }
        )
        forwarded = (
            (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        )
        secure_cookie = request.url.scheme == "https" or forwarded == "https"
        response.set_cookie(
            SESSION_COOKIE_NAME,
            token,
            max_age=resolved.session_ttl_sec,
            path="/",
            httponly=True,
            samesite="lax",
            secure=secure_cookie,
        )
        return response

    @app.post("/api/auth/logout")
    async def api_auth_logout(request: Request) -> JSONResponse:
        if standalone:
            response = JSONResponse({"authenticated": False})
            response.delete_cookie(SESSION_COOKIE_NAME, path="/")
            return response
        # 网关模式：身份由 Hub 会话决定，退出/切换账号必须结束 Hub 会话。
        if getattr(request.state, "identity", None) is None:
            raise ApiError(401, "TSB_AUTH_MISSING", "未登录：请先登录管理端")
        next_path = "/games"
        raw_body = await request.body()
        if raw_body.strip():
            try:
                payload = json.loads(raw_body)
            except (ValueError, UnicodeDecodeError) as cause:
                raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为合法 JSON") from cause
            if not isinstance(payload, dict):
                raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为 JSON 对象")
            next_path = _safe_next_path(payload.get("redirect"))
        hub_base = resolved.auth_hub_base_url
        if not hub_base:
            raise ApiError(
                503,
                "TSB_AUTH_HUB_NOT_CONFIGURED",
                "未配置 Hub 登录地址（TSB_AUTH_HUB_URL），无法退出 Hub 登录",
            )
        callback_url = f"{resolved.public_base_url}{next_path}"
        login_url = f"{hub_base}/login?callbackURL={quote(callback_url, safe='')}"
        cookie_header = hub_session_cookie_header(request.headers.get("cookie"))
        result = HubSignoutResult()
        if cookie_header:
            try:
                result = await asyncio.to_thread(request_hub_signout, hub_base, cookie_header)
            except HubSignoutError as cause:
                _auth_logger.warning("Hub 登出调用失败：%s", cause)
                raise ApiError(
                    502,
                    "TSB_AUTH_HUB_UNAVAILABLE",
                    "退出登录需要连接 Hub，但 Hub 暂时不可用，请稍后重试",
                ) from cause
        response = JSONResponse(
            {
                "authenticated": False,
                "auth_mode": "gateway",
                "hub_url": hub_base,
                "login_url": login_url,
                "redirect_url": result.provider_logout_url or login_url,
            }
        )
        for cookie in result.set_cookies:
            response.headers.append("set-cookie", cookie)
        return response

    # —— 任务 API（M1 / S4 最小） ——

    @app.get("/api/tasks")
    def api_list_tasks(request: Request) -> dict[str, Any]:
        service: TaskService = request.app.state.tasks
        return {"items": service.list_tasks()}

    @app.post("/api/tasks", status_code=201)
    async def api_create_task(request: Request) -> JSONResponse:
        service: TaskService = request.app.state.tasks
        payload = await _json_body(request)
        task, duplicate = service.create_task(payload)
        return JSONResponse(
            status_code=200 if duplicate else 201,
            content={"task": task, "duplicate": duplicate},
        )

    @app.post("/api/tasks/import", status_code=201)
    async def api_import_task(request: Request) -> JSONResponse:
        service: TaskService = request.app.state.tasks
        payload = await _json_body(request)
        task, duplicate = service.import_task(payload)
        return JSONResponse(
            status_code=200 if duplicate else 201,
            content={"task": task, "duplicate": duplicate},
        )

    @app.post("/api/tasks/import/batch")
    async def api_import_batch(request: Request) -> JSONResponse:
        service: TaskService = request.app.state.tasks
        payload = await _json_body(request)
        return JSONResponse(content=service.import_batch(payload))

    @app.get("/api/tasks/{task_id}")
    def api_get_task(task_id: int, request: Request) -> dict[str, Any]:
        service: TaskService = request.app.state.tasks
        return {"task": service.get_task(task_id)}

    @app.patch("/api/tasks/{task_id}")
    async def api_update_task(task_id: int, request: Request) -> dict[str, Any]:
        service: TaskService = request.app.state.tasks
        payload = await _json_body(request)
        return {"task": service.update_task(task_id, payload)}

    @app.post("/api/tasks/{task_id}/pause")
    def api_pause_task(task_id: int, request: Request) -> dict[str, Any]:
        service: TaskService = request.app.state.tasks
        return {"task": service.pause_task(task_id)}

    @app.post("/api/tasks/{task_id}/resume")
    def api_resume_task(task_id: int, request: Request) -> dict[str, Any]:
        service: TaskService = request.app.state.tasks
        return {"task": service.resume_task(task_id)}

    @app.post("/api/tasks/{task_id}/recheck")
    def api_recheck_task(task_id: int, request: Request) -> dict[str, Any]:
        service: TaskService = request.app.state.tasks
        return {"task": service.recheck_task(task_id)}

    @app.delete("/api/tasks/{task_id}")
    async def api_delete_task(task_id: int, request: Request) -> dict[str, Any]:
        service: TaskService = request.app.state.tasks
        payload = await _require_confirmed(request)
        raw = (request.query_params.get("delete_data") or str(payload.get("delete_data") or "false")).strip().lower()
        delete_data = raw in ("1", "true", "yes", "on")
        return service.delete_task(task_id, delete_data=delete_data)

    # —— 分享 API（M1 / S5 最小） ——

    @app.post("/api/tasks/{task_id}/share")
    async def api_create_share(task_id: int, request: Request) -> dict[str, Any]:
        service: ShareService = request.app.state.shares
        payload = await _json_body(request)
        return service.create_share(task_id, payload, request.headers)

    @app.get("/api/shares")
    def api_list_shares(request: Request) -> dict[str, Any]:
        service: ShareService = request.app.state.shares
        return {"items": service.list_shares(request.headers)}

    @app.delete("/api/shares/{share_id}")
    async def api_revoke_share(share_id: int, request: Request) -> dict[str, Any]:
        service: ShareService = request.app.state.shares
        await _require_confirmed(request)
        return service.revoke_share(share_id, request.headers)

    # —— 目录上游与聚合 API（S2） ——

    @app.get("/api/catalog/sources")
    def api_list_sources(request: Request) -> dict[str, Any]:
        service: CatalogService = request.app.state.catalog
        return {"items": service.list_sources()}

    @app.post("/api/catalog/sources", status_code=201)
    async def api_create_source(request: Request) -> JSONResponse:
        service: CatalogService = request.app.state.catalog
        payload = await _json_body(request)
        return JSONResponse(status_code=201, content={"source": service.create_source(payload)})

    @app.put("/api/catalog/sources/{source_id}")
    async def api_update_source(source_id: int, request: Request) -> dict[str, Any]:
        service: CatalogService = request.app.state.catalog
        payload = await _json_body(request)
        source, aggregate = service.update_source(source_id, payload)
        publish_summary: dict[str, Any] | None = None
        if aggregate.get("changed"):
            publish_service: PublishService = request.app.state.publish
            publish_summary = publish_service.maybe_auto_publish()
        return {"source": source, "aggregate": aggregate, "publish": publish_summary}

    @app.delete("/api/catalog/sources/{source_id}")
    async def api_delete_source(source_id: int, request: Request) -> dict[str, Any]:
        service: CatalogService = request.app.state.catalog
        await _require_confirmed(request)
        aggregate = service.delete_source(source_id)
        publish_summary: dict[str, Any] | None = None
        if aggregate.get("changed"):
            publish_service: PublishService = request.app.state.publish
            publish_summary = publish_service.maybe_auto_publish()
        return {
            "deleted": True,
            "source_id": source_id,
            "aggregate": aggregate,
            "publish": publish_summary,
        }

    @app.post("/api/catalog/sources/{source_id}/test")
    def api_test_source(source_id: int, request: Request) -> dict[str, Any]:
        service: CatalogService = request.app.state.catalog
        return {"result": service.test_source(source_id)}

    @app.post("/api/catalog/sources/{source_id}/sync")
    def api_sync_source(source_id: int, request: Request) -> dict[str, Any]:
        service: CatalogService = request.app.state.catalog
        result, aggregate = service.sync_source(source_id)
        publish_summary: dict[str, Any] | None = None
        if aggregate.get("changed"):
            publish_service: PublishService = request.app.state.publish
            publish_summary = publish_service.maybe_auto_publish()
        return {
            "ok": bool(result.get("ok")),
            "result": result,
            "source": service.get_source(source_id),
            "aggregate": aggregate,
            "publish": publish_summary,
        }

    @app.post("/api/catalog/sync")
    def api_sync_all(request: Request) -> dict[str, Any]:
        service: CatalogService = request.app.state.catalog
        results, aggregate = service.sync_sources(None)
        publish_summary: dict[str, Any] | None = None
        if aggregate.get("changed"):
            publish_service: PublishService = request.app.state.publish
            publish_summary = publish_service.maybe_auto_publish()
        return {
            "ok": all(bool(item.get("ok")) for item in results),
            "results": results,
            "aggregate": aggregate,
            "publish": publish_summary,
        }

    @app.get("/api/media/image")
    def api_media_image(request: Request, u: str = "", w: int = 360) -> Response:
        proxy: MediaProxy = request.app.state.media
        if not u.strip():
            raise ApiError(400, "TSB_MEDIA_INVALID_URL", "缺少图片地址参数 u")
        try:
            result = proxy.get_image(u, w, request.headers.get("if-none-match"))
        except MediaError as exc:
            raise ApiError(exc.status_code, exc.code, exc.message) from exc
        headers = {
            "Cache-Control": "private, max-age=604800",
            "ETag": result.etag,
            "Vary": "Accept",
            "X-Content-Type-Options": "nosniff",
        }
        if result.status == 304:
            return Response(status_code=304, headers=headers)
        return Response(
            content=result.body or b"",
            media_type=result.media_type,
            headers=headers,
        )

    @app.get("/media/custom/{filename}")
    def api_custom_media(filename: str, request: Request) -> Response:
        service: LibraryService = request.app.state.library
        data = service.read_custom_media(filename)
        if data is None:
            raise ApiError(404, "TSB_NOT_FOUND", "图片不存在")
        headers = {
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        }
        return Response(content=data, media_type="image/webp", headers=headers)

    @app.head("/media/custom/{filename}")
    def api_custom_media_head(filename: str, request: Request) -> Response:
        service: LibraryService = request.app.state.library
        data = service.read_custom_media(filename)
        if data is None:
            raise ApiError(404, "TSB_NOT_FOUND", "图片不存在")
        headers = {
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
            "Content-Length": str(len(data)),
        }
        return Response(content=b"", media_type="image/webp", headers=headers)

    def _torrent_download_response(btih: str, request: Request, *, head_only: bool) -> Response:
        service: LibraryService = request.app.state.library
        path = service.torrent_file_path(btih)
        if path is None:
            raise ApiError(404, "TSB_TORRENT_NOT_FOUND", "种子文件不存在")
        try:
            data = path.read_bytes()
        except OSError as cause:
            raise ApiError(404, "TSB_TORRENT_NOT_FOUND", "种子文件读取失败") from cause
        headers = {
            "Cache-Control": "no-cache",
            "Content-Disposition": f'attachment; filename="{path.name}"',
            "X-Content-Type-Options": "nosniff",
        }
        if head_only:
            headers["Content-Length"] = str(len(data))
            return Response(content=b"", media_type="application/x-bittorrent", headers=headers)
        return Response(content=data, media_type="application/x-bittorrent", headers=headers)

    @app.get("/t/{btih}.torrent")
    def api_torrent_download(btih: str, request: Request) -> Response:
        return _torrent_download_response(btih, request, head_only=False)

    @app.head("/t/{btih}.torrent")
    def api_torrent_download_head(btih: str, request: Request) -> Response:
        return _torrent_download_response(btih, request, head_only=True)

    @app.get("/api/catalog/games")
    def api_list_games(request: Request) -> dict[str, Any]:
        service: CatalogService = request.app.state.catalog
        anonymous = _is_anonymous_request(request)
        params = dict(request.query_params)
        if anonymous:
            # 访客不可按任务归属筛选/推断任务列表
            params.pop("has_task", None)
        result = service.list_games(params)
        if anonymous:
            _strip_task_fields(result.get("items") or [])
            _strip_task_fields(result.get("similar_items") or [])
        return result

    @app.get("/api/catalog/collections")
    def api_list_collections(request: Request) -> dict[str, Any]:
        service: CatalogService = request.app.state.catalog
        return service.list_collections()

    @app.post("/api/catalog/collections/refresh")
    def api_refresh_collections(request: Request) -> dict[str, Any]:
        service: CatalogService = request.app.state.catalog
        summary = service.sync_collections(force=True)
        return {"summary": summary, "collections": service.list_collections()}

    @app.get("/api/catalog/games/{game_id}")
    def api_get_game(game_id: int, request: Request) -> dict[str, Any]:
        service: CatalogService = request.app.state.catalog
        game = service.get_game(game_id)
        anonymous = _is_anonymous_request(request)
        task = None
        if anonymous:
            _strip_task_fields(
                [game, *(game.get("versions") or []), *(game.get("related") or [])]
            )
        else:
            task_id = game.get("task_id")
            if task_id is not None:
                task_service: TaskService = request.app.state.tasks
                try:
                    task = task_service.get_task(int(task_id))
                except ApiError:
                    task = None
        return {"game": game, "task": task}

    # —— 自建游戏库 API（上传/本地文件夹制种、自建游戏详情与截图） ——

    @app.get("/api/library/browse")
    def api_library_browse(request: Request, path: str = "") -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        return service.browse(path or None)

    @app.get("/api/library/inspect")
    def api_library_inspect(request: Request, path: str = "") -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        return {"source": service.inspect_source(path)}

    @app.get("/api/library/uploads")
    def api_library_list_uploads(request: Request) -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        return service.list_uploads()

    @app.post("/api/library/uploads", status_code=201)
    async def api_library_start_upload(request: Request) -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        return service.start_upload(await _json_body(request))

    @app.put("/api/library/uploads/{upload_id}/chunk")
    async def api_library_upload_chunk(upload_id: str, request: Request) -> dict[str, Any]:
        raw_offset = request.query_params.get("offset", "")
        try:
            offset = int(raw_offset)
        except (TypeError, ValueError) as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "offset 须为非负整数") from cause
        if offset < 0:
            raise ApiError(400, "TSB_INVALID_REQUEST", "offset 须为非负整数")
        body = await _read_limited_body(
            request,
            MAX_CHUNK_BYTES,
            "TSB_UPLOAD_TOO_LARGE",
            f"单个分片不能超过 {MAX_CHUNK_BYTES // 1024 // 1024} MiB",
        )
        service: LibraryService = request.app.state.library
        return service.append_upload(upload_id, offset, body)

    @app.post("/api/library/uploads/{upload_id}/complete")
    def api_library_complete_upload(upload_id: str, request: Request) -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        return service.complete_upload(upload_id)

    @app.delete("/api/library/uploads/{upload_id}")
    async def api_library_cancel_upload(upload_id: str, request: Request) -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        await _require_confirmed(request)
        return service.cancel_upload(upload_id)

    @app.get("/api/library/games")
    def api_library_list_games(request: Request) -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        return service.list_games()

    @app.post("/api/library/games", status_code=201)
    async def api_library_create_game(request: Request) -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        return service.create_game(await _json_body(request))

    @app.get("/api/library/games/{game_id}")
    def api_library_get_game(game_id: int, request: Request) -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        return service.get_game(game_id)

    @app.put("/api/library/games/{game_id}")
    async def api_library_update_game(game_id: int, request: Request) -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        return service.update_game(game_id, await _json_body(request))

    @app.delete("/api/library/games/{game_id}")
    async def api_library_delete_game(game_id: int, request: Request) -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        await _require_confirmed(request)
        return service.delete_game(game_id)

    @app.post("/api/library/games/{game_id}/images")
    async def api_library_add_image(
        game_id: int, request: Request, kind: str = "cover", filename: str = ""
    ) -> dict[str, Any]:
        raw = await _read_limited_body(
            request,
            MAX_CUSTOM_SIZE_BYTES,
            "TSB_LIBRARY_MEDIA_TOO_LARGE",
            "图片体积超过上限（最大 12 MB）",
        )
        service: LibraryService = request.app.state.library
        return service.add_game_image(game_id, kind, raw, filename=filename)

    @app.delete("/api/library/games/{game_id}/images")
    async def api_library_remove_image(
        game_id: int, request: Request, url: str = "", kind: str = ""
    ) -> dict[str, Any]:
        await _require_confirmed(request)
        if not url:
            raise ApiError(400, "TSB_INVALID_REQUEST", "缺少图片地址参数 url")
        service: LibraryService = request.app.state.library
        return service.remove_game_image(game_id, url, kind)

    @app.post("/api/library/publish", status_code=202)
    async def api_library_publish(request: Request) -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        return service.start_publish(await _json_body(request))

    @app.get("/api/library/jobs/{job_id}")
    def api_library_job(job_id: str, request: Request) -> dict[str, Any]:
        service: LibraryService = request.app.state.library
        return service.get_job(job_id)

    # —— 目录发布 API（S3） ——

    def _direct_base(request: Request) -> str | None:
        if standalone:
            return None
        return verify_direct_base(
            headers=request.headers,
            secret=resolved.gateway_secret,
            max_skew_sec=resolved.gateway_max_skew_sec,
        )

    @app.get("/api/publish")
    def api_publish_status(request: Request) -> dict[str, Any]:
        service: PublishService = request.app.state.publish
        return service.status(_direct_base(request))

    @app.put("/api/publish/settings")
    async def api_publish_settings(request: Request) -> dict[str, Any]:
        service: PublishService = request.app.state.publish
        payload = await _json_body(request)
        return service.update_settings(payload, _direct_base(request))

    @app.post("/api/publish/rebuild")
    def api_publish_rebuild(request: Request) -> dict[str, Any]:
        service: PublishService = request.app.state.publish
        summary = service.rebuild()
        return {"rebuild": summary, "publish": service.status(_direct_base(request))}

    @app.get("/api/publish/preview/{lang}")
    def api_publish_preview(lang: str, request: Request) -> dict[str, Any]:
        service: PublishService = request.app.state.publish
        raw_limit = request.query_params.get("limit")
        if raw_limit is None or raw_limit == "":
            limit = 5
        else:
            try:
                limit = int(raw_limit)
            except ValueError as cause:
                raise ApiError(400, "TSB_INVALID_REQUEST", "limit 须为 1~20 的整数") from cause
        return service.preview(lang, limit)

    @app.get("/api/publish/releases")
    def api_publish_releases(request: Request) -> dict[str, Any]:
        service: PublishService = request.app.state.publish
        lang = request.query_params.get("lang") or None
        raw_limit = request.query_params.get("limit")
        try:
            limit = int(raw_limit) if raw_limit else 50
        except ValueError as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "limit 须为整数") from cause
        return {"items": service.list_releases(lang, limit=limit)}

    @app.post("/api/publish/releases/{release_id}/rollback")
    def api_publish_rollback(release_id: int, request: Request) -> dict[str, Any]:
        service: PublishService = request.app.state.publish
        return {"publish": service.rollback(release_id, _direct_base(request))}

    @app.post("/api/publish/access-token/rotate")
    def api_publish_access_token_rotate(request: Request) -> dict[str, Any]:
        service: PublishService = request.app.state.publish
        return service.rotate_access_token(_direct_base(request))

    def _public_catalog_response(
        service: PublishService,
        *,
        lang: str,
        file_name: str,
        token: str | None,
        token_route: bool,
        request: Request,
    ) -> Response:
        status_code, headers, body, content_length = service.public_file(
            lang=lang,
            file_name=file_name,
            token=token,
            token_route=token_route,
            method=request.method,
            headers=request.headers,
            accept_encoding=request.headers.get("accept-encoding"),
        )
        if status_code == 304:
            return Response(status_code=304, headers=headers, media_type=None)
        if request.method.upper() == "HEAD":
            merged = dict(headers)
            merged["Content-Length"] = str(content_length or 0)
            return Response(content=b"", status_code=status_code, headers=merged, media_type=None)
        return Response(content=body or b"", status_code=status_code, headers=headers, media_type=None)

    @app.api_route("/catalog/{lang}/{file_name}", methods=["GET", "HEAD"])
    def public_catalog(lang: str, file_name: str, request: Request) -> Response:
        service: PublishService = request.app.state.publish
        return _public_catalog_response(
            service, lang=lang, file_name=file_name, token=None, token_route=False, request=request
        )

    @app.api_route("/c/{token}/{lang}/{file_name}", methods=["GET", "HEAD"])
    def public_catalog_token(
        token: str, lang: str, file_name: str, request: Request
    ) -> Response:
        service: PublishService = request.app.state.publish
        return _public_catalog_response(
            service, lang=lang, file_name=file_name, token=token, token_route=True, request=request
        )

    # —— 可热生效设置（S6 / S4 增强） ——

    @app.get("/api/settings")
    def api_get_settings(request: Request) -> dict[str, Any]:
        service: SettingsService = request.app.state.settings_service
        return {"settings": service.get_settings()}

    @app.put("/api/settings")
    async def api_put_settings(request: Request) -> dict[str, Any]:
        service: SettingsService = request.app.state.settings_service
        payload = await _json_body(request)
        result = service.update_settings(payload, confirmed=payload.get("confirmed", False))
        old = result["changes"]["old"]
        new = result["changes"]["new"]
        identity = getattr(request.state, "identity", None)
        actor_email = str(getattr(identity, "email", "") or "")
        actor_user_id = str(getattr(identity, "user_id", "") or "")
        actor_role = "admin" if getattr(request.state, "is_admin", False) else "readonly"
        if not bool(old["automation.retry_failed"]) and bool(new["automation.retry_failed"]):
            from .retry_policy import retry_scope_summary

            record_event(
                resolved.db_path,
                action="settings.retry_failed_enabled",
                method=request.method,
                path=request.url.path,
                target="",
                status_code=200,
                actor_email=actor_email,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                detail="开启失败任务自动重试；" + retry_scope_summary(new),
            )
        elif bool(old["automation.retry_failed"]) and not bool(new["automation.retry_failed"]):
            record_event(
                resolved.db_path,
                action="settings.retry_failed_disabled",
                method=request.method,
                path=request.url.path,
                target="",
                status_code=200,
                actor_email=actor_email,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                detail="关闭失败任务自动重试；不再自动重派失败任务",
            )
        if (
            old["automation.on_install_done_action"] != "shutdown"
            and new["automation.on_install_done_action"] == "shutdown"
        ):
            record_event(
                resolved.db_path,
                action="settings.auto_shutdown_enabled",
                method=request.method,
                path=request.url.path,
                target="",
                status_code=200,
                actor_email=actor_email,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                detail="开启安装完成后自动关机；自动下发的关机任务走既有二次确认门禁",
            )
        elif (
            old["automation.on_install_done_action"] == "shutdown"
            and new["automation.on_install_done_action"] != "shutdown"
        ):
            record_event(
                resolved.db_path,
                action="settings.auto_shutdown_disabled",
                method=request.method,
                path=request.url.path,
                target="",
                status_code=200,
                actor_email=actor_email,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                detail="关闭安装完成后自动关机；恢复默认 none，不再自动下发关机任务",
            )
        auto_sync_changed = [
            k for k in new if k.startswith("media.auto_sync_") and old.get(k) != new.get(k)
        ]
        if not bool(old["media.auto_sync_enabled"]) and bool(new["media.auto_sync_enabled"]):
            record_event(
                resolved.db_path,
                action="media.auto_sync_enabled",
                method=request.method,
                path=request.url.path,
                target="",
                status_code=200,
                actor_email=actor_email,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                detail="开启定时相册增量自动同步；按既有间隔/子目录/限额触发既有素材同步任务，不删设备原文件",
            )
        elif bool(old["media.auto_sync_enabled"]) and not bool(new["media.auto_sync_enabled"]):
            record_event(
                resolved.db_path,
                action="media.auto_sync_disabled",
                method=request.method,
                path=request.url.path,
                target="",
                status_code=200,
                actor_email=actor_email,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                detail="关闭定时相册增量自动同步；不再自动触发素材同步任务",
            )
        elif auto_sync_changed and bool(new["media.auto_sync_enabled"]):
            record_event(
                resolved.db_path,
                action="media.auto_sync_config",
                method=request.method,
                path=request.url.path,
                target="",
                status_code=200,
                actor_email=actor_email,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                detail=f"调整定时相册同步参数：{', '.join(auto_sync_changed)}",
            )
        return {"settings": result["settings"]}

    @app.get("/api/settings/notify")
    def api_get_notify_settings(request: Request) -> dict[str, Any]:
        service: NotificationService = request.app.state.notify
        return {"config": service.config()}

    @app.post("/api/settings/notify/test")
    async def api_test_notify(request: Request) -> dict[str, Any]:
        _require_admin(request)
        service: NotificationService = request.app.state.notify
        result = service.test_send()
        identity = getattr(request.state, "identity", None)
        record_event(
            resolved.db_path,
            action="notify.test",
            method=request.method,
            path=request.url.path,
            target="",
            status_code=200 if result.get("ok") else 502,
            actor_email=str(getattr(identity, "email", "") or ""),
            actor_user_id=str(getattr(identity, "user_id", "") or ""),
            actor_role="admin" if getattr(request.state, "is_admin", False) else "readonly",
        )
        return result

    # —— 系统统计（最小） ——

    @app.get("/api/system/stats")
    def api_system_stats(request: Request) -> dict[str, Any]:
        service: TaskService = request.app.state.tasks
        return service.system_stats()

    @app.get("/api/system/alerts")
    def api_system_alerts(request: Request) -> dict[str, Any]:
        service: AlertService = request.app.state.alerts
        raw_limit = request.query_params.get("limit")
        try:
            limit = int(raw_limit) if raw_limit else 20
        except ValueError as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "limit 须为整数") from cause
        return service.status(limit=limit)

    @app.post("/api/system/alerts/check")
    def api_system_alerts_check(request: Request) -> dict[str, Any]:
        service: AlertService = request.app.state.alerts
        result = service.evaluate()
        return {"result": result, "status": service.status()}

    @app.get("/api/system/media-health")
    def api_system_media_health(request: Request) -> dict[str, Any]:
        service: MediaProxy = request.app.state.media
        return service.health()

    # —— 操作审计日志（只读查询：所有已登录账号均可查看） ——

    @app.get("/api/audit-logs")
    def api_audit_logs(request: Request) -> dict[str, Any]:
        raw_limit = request.query_params.get("limit")
        try:
            limit = int(raw_limit) if raw_limit else 100
        except ValueError as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "limit 须为整数") from cause
        if limit < 1 or limit > 200:
            raise ApiError(400, "TSB_INVALID_REQUEST", "limit 须为 1~200 的整数")
        return list_audit_logs(
            resolved.db_path,
            limit=limit,
            action=request.query_params.get("action"),
            result=request.query_params.get("result"),
            actor=request.query_params.get("actor"),
        )

    # —— 设备接入与远程下发（B6 阶段 1；协议见 docs/15 §12）——

    def _authenticate_device(request: Request) -> tuple[DeviceService, dict[str, Any]]:
        svc: DeviceService = request.app.state.devices
        dev = svc.authenticate(request.headers.get("x-device-token"))
        if dev is None:
            raise ApiError(401, "TSB_DEVICE_UNAUTHORIZED", "设备 token 无效或缺失")
        return svc, dev

    def _require_admin(request: Request) -> None:
        if not getattr(request.state, "is_admin", False):
            raise ApiError(403, "TSB_FORBIDDEN_READONLY", "仅管理员可执行该操作")

    def _is_admin(request: Request) -> bool:
        return bool(getattr(request.state, "is_admin", False))

    def _acl_service(request: Request) -> AclService:
        return request.app.state.acl

    def _require_device_view(request: Request, device_id: str) -> None:
        """设备详情/历史/活动等只读访问：管理员 bypass；ACL 未配置沿用现状；已配置则须 view 权限。"""
        if _is_admin(request):
            return
        acl = _acl_service(request)
        if not acl.can(request.state.acl_actor, device_id, VIEW):
            raise ApiError(404, "TSB_DEVICE_NOT_FOUND", "设备不存在或无权访问")

    def _require_device_perm(request: Request, device_id: str, perm: str) -> None:
        """设备写/分级动作：管理员 bypass；先校验可见性（不可见 404 防 IDOR），再校验动作权限（缺权 403）。"""
        if _is_admin(request):
            return
        acl = _acl_service(request)
        actor = request.state.acl_actor
        if not acl.can(actor, device_id, VIEW):
            raise ApiError(404, "TSB_DEVICE_NOT_FOUND", "设备不存在或无权访问")
        if not acl.can(actor, device_id, perm):
            # 无任何 ACL 条目沿用只读口径；已配置授权但缺该动作权限记设备越权。
            if acl.allowed_device_ids(actor) is None:
                raise ApiError(403, "TSB_FORBIDDEN_READONLY", "当前账号为只读，仅管理员可执行写操作")
            raise ApiError(403, "TSB_FORBIDDEN_DEVICE", "当前账号无权对该设备执行此操作")

    def _require_device_diagnostic(request: Request, device_id: str) -> None:
        """诊断包导出：管理员 bypass；非管理员须可见设备且持有任一写权限（传输/安装/危险）。"""
        if _is_admin(request):
            return
        acl = _acl_service(request)
        actor = request.state.acl_actor
        if not acl.can(actor, device_id, VIEW):
            raise ApiError(404, "TSB_DEVICE_NOT_FOUND", "设备不存在或无权访问")
        if not any(acl.can(actor, device_id, perm) for perm in (TRANSFER, INSTALL, DANGER)):
            if acl.allowed_device_ids(actor) is None:
                raise ApiError(403, "TSB_FORBIDDEN_READONLY", "当前账号为只读，仅管理员可执行写操作")
            raise ApiError(403, "TSB_FORBIDDEN_DEVICE", "当前账号无权导出该设备诊断包")

    def _actor_key(request: Request) -> str:
        identity = getattr(request.state, "identity", None)
        if identity is not None:
            return str(identity.email or identity.user_id or "")
        return _client_key(request)

    def _rate_limit(action: str, request: Request, device_id: str = "") -> None:
        ratelimit.enforce(action, _actor_key(request), device_id)

    def _audit_device_download(request: Request, action: str, target: str) -> None:
        identity = getattr(request.state, "identity", None)
        record_event(
            resolved.db_path,
            action=action,
            method=request.method,
            path=request.url.path,
            target=target,
            status_code=200,
            actor_email=str(getattr(identity, "email", "") or ""),
            actor_user_id=str(getattr(identity, "user_id", "") or ""),
            actor_role="admin" if getattr(request.state, "is_admin", False) else "readonly",
        )

    @app.post("/api/devices/me/heartbeat")
    async def api_device_heartbeat(request: Request) -> dict[str, Any]:
        svc, dev = _authenticate_device(request)
        payload = await _json_body(request)
        return svc.heartbeat(dev["device_id"], payload)

    @app.post("/api/devices/me/crash")
    async def api_device_crash(request: Request) -> dict[str, Any]:
        """设备自上报崩溃现场（预留；当前 sysmodule 未接入，平台侧解析/入库/去重已就绪）。"""
        svc, dev = _authenticate_device(request)
        payload = await _json_body(request)
        text = str(payload.get("text") or "")
        source = str(payload.get("source") or "crash_report")
        return svc.crash.ingest(dev["device_id"], text, source=source,
                                firmware=str(payload.get("firmware") or ""))

    @app.post("/api/devices/register", status_code=201)
    async def api_device_register(request: Request) -> dict[str, Any]:
        payload = await _json_body(request)
        svc: DeviceService = request.app.state.devices
        return svc.register(
            device_id=payload.get("device_id", ""),
            hostname=payload.get("hostname", ""),
            firmware=payload.get("firmware", ""),
            capabilities=payload.get("capabilities", []),
        )

    @app.get("/api/devices/me/tasks")
    async def api_device_pending(request: Request) -> dict[str, Any]:
        svc, dev = _authenticate_device(request)
        # H1：wait=<秒> 触发服务端长轮询；缺省/空值保持旧语义立即返回（旧设备兼容）。
        return {"items": await svc.wait_for_tasks(dev["device_id"], request.query_params.get("wait"))}

    @app.post("/api/devices/me/tasks/{task_id}/report")
    async def api_device_report(task_id: int, request: Request) -> dict[str, Any]:
        svc, dev = _authenticate_device(request)
        payload = await _json_body(request)
        # L1：v49+ 设备在真正取走任务时带 picked_at（epoch 秒）与 poll_gap（上次回包→本次取任务秒数）；
        # 旧固件不带这两个字段，平台按 None 处理并回退 updated_at 代理锚点（迁移 035）。
        return svc.report_task(
            device_id=dev["device_id"],
            task_pk=task_id,
            state=payload.get("state", ""),
            result_code=payload.get("result_code", 0),
            result_msg=payload.get("result_msg", ""),
            detail=payload.get("detail"),
            picked_at=payload.get("picked_at"),
            poll_gap=payload.get("poll_gap"),
            device_now=payload.get("device_now"),
        )

    @app.get("/api/devices")
    def api_list_devices(request: Request) -> dict[str, Any]:
        allowed = None if _is_admin(request) else getattr(request.state, "acl_allowed", None)
        return {"items": request.app.state.devices.list_devices(allowed_ids=allowed)}

    @app.get("/api/devices/stats")
    def api_device_stats(request: Request) -> dict[str, Any]:
        # 只读统计：在线率 / 离线原因分布 / 传输统计；与设备列表同口径，已登录只读账号可读
        return {"stats": request.app.state.devices.device_stats()}

    @app.get("/api/devices/metrics")
    def api_device_metrics(request: Request) -> dict[str, Any]:
        # E4 只读指标聚合：成功率/失败分布/传输速度/转换耗时/存储趋势/事件时间线；只读账号可读
        svc: ObservabilityService = request.app.state.observability
        device_id = (request.query_params.get("device_id") or "").strip() or None
        if device_id is not None:
            _require_device_view(request, device_id)
        raw_window = request.query_params.get("window_hours")
        raw_limit = request.query_params.get("limit")
        try:
            window_hours = int(raw_window) if raw_window else 24
            limit = int(raw_limit) if raw_limit else 50
        except ValueError as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "window_hours/limit 须为整数") from cause
        return svc.metrics(device_id=device_id, window_hours=window_hours, limit=limit)

    @app.get("/api/health-panel")
    def api_health_panel(request: Request) -> dict[str, Any]:
        # I2 平台与设备健康只读聚合：仅管理员可见；只读不写库、不改 settings、不下发设备命令
        # （docs/17 §I I2；口径见 docs/05 §I2；J2 设备通道延迟窗口 ?window_min=；Q2 趋势 ?days=）。
        _require_admin(request)
        raw_window = request.query_params.get("window_min")
        try:
            window_min = int(raw_window) if raw_window else 30
        except ValueError as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "window_min 须为整数") from cause
        raw_days = request.query_params.get("days")
        try:
            days = int(raw_days) if raw_days else 7
        except ValueError as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "days 须为整数") from cause
        panel = request.app.state.observability.health_panel(window_min=window_min, days=days)
        # T3 备份可观测：只读汇总并入面板（不写 settings、不触发备份、不新增线程）。
        panel["backup"] = request.app.state.backups.health_summary()
        return panel

    @app.get("/api/devices/alerts")
    def api_device_alerts(request: Request) -> dict[str, Any]:
        # E4 告警状态只读：激活项/静默名单/最近事件；不触发评估
        return request.app.state.observability.alerts_status()

    @app.post("/api/devices/alerts/check")
    def api_device_alerts_check(request: Request) -> dict[str, Any]:
        # E4 立即执行一轮告警评估（规则同后台巡检）；写方法由网关/会话鉴权收口
        return request.app.state.observability.evaluate_alerts()

    # —— F3 定时维护与存储巡检（docs/17 §F F3）——

    @app.get("/api/maintenance/status")
    def api_maintenance_status(request: Request) -> dict[str, Any]:
        # 只读：最近清理执行摘要、巡检状态与阈值；不触发扫描/评估
        return request.app.state.maintenance.status()

    # —— J1 相册定时增量自动同步（docs/17 §J J1）——

    @app.get("/api/media-auto-sync/status")
    def api_media_auto_sync_status(request: Request) -> dict[str, Any]:
        # 只读：配置回显 + 最近一轮触发时间/结果/原因/下次预计；不触发同步
        return request.app.state.media_auto_sync.status()

    @app.post("/api/maintenance/cleanup/preview")
    async def api_maintenance_cleanup_preview(request: Request) -> dict[str, Any]:
        _require_admin(request)
        svc: MaintenanceService = request.app.state.maintenance
        await _optional_json_body(request)
        report = svc.run_cleanup(dry_run=True, confirmed=True, actor=_actor_key(request))
        identity = getattr(request.state, "identity", None)
        record_event(
            resolved.db_path,
            action="maintenance.cleanup_preview",
            method=request.method,
            path=request.url.path,
            target="",
            status_code=200,
            actor_email=str(getattr(identity, "email", "") or ""),
            actor_user_id=str(getattr(identity, "user_id", "") or ""),
            actor_role="admin" if getattr(request.state, "is_admin", False) else "readonly",
            detail=f"dry-run 预演：候选 {report['summary']['eligible']} 项 / "
            f"{report['summary']['bytes_eligible']} B，跳过 {report['summary']['skipped']} 项",
        )
        return report

    @app.post("/api/maintenance/cleanup/run")
    async def api_maintenance_cleanup_run(request: Request) -> dict[str, Any]:
        _require_admin(request)
        svc: MaintenanceService = request.app.state.maintenance
        payload = await _optional_json_body(request)
        dry_run = payload.get("dry_run")
        confirmed = bool(payload.get("confirmed", False))
        report = svc.run_cleanup(
            dry_run=None if dry_run is None else bool(dry_run),
            confirmed=confirmed,
            actor=_actor_key(request),
        )
        identity = getattr(request.state, "identity", None)
        summary = report["summary"]
        deletion = report.get("deletion") or {}
        record_event(
            resolved.db_path,
            action="maintenance.cleanup_run",
            method=request.method,
            path=request.url.path,
            target="",
            status_code=200,
            actor_email=str(getattr(identity, "email", "") or ""),
            actor_user_id=str(getattr(identity, "user_id", "") or ""),
            actor_role="admin" if getattr(request.state, "is_admin", False) else "readonly",
            detail=f"模式 {report['last_run']['mode']}；删除 {deletion.get('deleted', 0)} 项 / "
            f"{deletion.get('bytes_freed', 0)} B，候选 {summary['eligible']} 项",
        )
        return report

    @app.post("/api/maintenance/inspect/check")
    def api_maintenance_inspect_check(request: Request) -> dict[str, Any]:
        _require_admin(request)
        return request.app.state.maintenance.evaluate_inspection()

    # —— §S S1 SQLite 在线备份（docs/17 §S；无在线恢复/覆盖入口）——

    @app.get("/api/backups/status")
    def api_backups_status(request: Request) -> dict[str, Any]:
        _require_admin(request)
        return request.app.state.backups.status()

    @app.post("/api/backups/run")
    async def api_backups_run(request: Request) -> dict[str, Any]:
        _require_admin(request)
        svc: BackupService = request.app.state.backups
        payload = await _optional_json_body(request)
        confirmed = bool(payload.get("confirmed", False))
        if not confirmed:
            raise ApiError(
                400,
                "TSB_CONFIRM_REQUIRED",
                "手动备份为管理员操作，须二次确认（confirmed=true）",
            )
        result = svc.run_backup(trigger="manual", actor=_actor_key(request))
        identity = getattr(request.state, "identity", None)
        record_event(
            resolved.db_path,
            action="backup.run",
            method=request.method,
            path=request.url.path,
            target=str(result.get("file") or result.get("last_file") or ""),
            status_code=200 if result.get("ok") else 500,
            actor_email=str(getattr(identity, "email", "") or ""),
            actor_user_id=str(getattr(identity, "user_id", "") or ""),
            actor_role="admin" if getattr(request.state, "is_admin", False) else "readonly",
            detail=f"触发 {result.get('file') or result.get('reason')}；ok={bool(result.get('ok'))}",
        )
        if not result.get("ok"):
            raise ApiError(500, "TSB_BACKUP_FAILED", result.get("error") or result.get("reason") or "备份失败")
        return result

    @app.post("/api/backups/{name}/verify")
    async def api_backups_verify(request: Request, name: str) -> dict[str, Any]:
        _require_admin(request)
        return request.app.state.backups.verify(name)

    @app.post("/api/devices", status_code=201)
    async def api_device_create(request: Request) -> JSONResponse:
        _require_admin(request)
        payload = await _json_body(request)
        svc: DeviceService = request.app.state.devices
        identity = getattr(request.state, "identity", None)
        created_by = str(
            getattr(identity, "email", "") or getattr(identity, "user_id", "") or ""
        )
        result = svc.create_device(payload.get("name"), created_by=created_by)
        return JSONResponse(status_code=201, content=result)

    @app.patch("/api/devices/{device_id}")
    def api_device_rename(device_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
        _require_admin(request)
        svc: DeviceService = request.app.state.devices
        return svc.rename_device(device_id, payload.get("name"))

    @app.post("/api/devices/{device_id}/token/rotate")
    async def api_device_rotate(device_id: str, request: Request) -> dict[str, Any]:
        _require_admin(request)
        _require_device_perm(request, device_id, DANGER)
        _rate_limit("device.token_rotate", request, device_id)
        payload = await _json_body(request)
        svc: DeviceService = request.app.state.devices
        return svc.rotate_token(device_id, confirmed=payload.get("confirmed", False))

    @app.post("/api/devices/{device_id}/token/rotate/revert")
    async def api_device_revert_token(device_id: str, request: Request) -> dict[str, Any]:
        _require_admin(request)
        _require_device_perm(request, device_id, DANGER)
        _rate_limit("device.token_rotate", request, device_id)
        payload = await _json_body(request)
        svc: DeviceService = request.app.state.devices
        return svc.revert_token(device_id, confirmed=payload.get("confirmed", False))

    @app.get("/api/devices/{device_id}/config")
    def api_device_config(device_id: str, request: Request) -> Response:
        _require_admin(request)
        svc: DeviceService = request.app.state.devices
        text = svc.build_config(device_id)
        _audit_device_download(request, "device.config.download", device_id)
        return Response(
            content=text,
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="remote.conf"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/devices/{device_id}/bundle")
    def api_device_bundle(device_id: str, request: Request) -> Response:
        _require_admin(request)
        svc: DeviceService = request.app.state.devices
        data, filename = svc.build_bundle(device_id)
        _audit_device_download(request, "device.bundle.download", device_id)
        return Response(
            content=data,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    # —— I3 多设备接入向导（docs/17 §I I3）：只读向导说明 + 设备自检 + 占位 conf 模板 ——

    @app.get("/api/devices/onboarding/template")
    def api_device_onboarding_template(request: Request) -> dict[str, Any]:
        # 通用向导载荷（设备无关、不含凭据）：字段说明、SD 写入步骤、错误码排查；只读身份可查看。
        return wizard_template(platform_url=resolved.public_base_url.rstrip("/"))

    @app.get("/api/devices/{device_id}/onboarding")
    def api_device_onboarding(device_id: str, request: Request) -> dict[str, Any]:
        # 设备接入向导状态：只读视图权限；自检基于 devices 真实心跳字段，不下发命令、不写库。
        _require_device_view(request, device_id)
        svc: DeviceService = request.app.state.devices
        row = svc.get_device(device_id)  # 不存在 → 404
        now = int(time.time())
        check = self_check(row, now=now)
        device_summary = {
            "device_id": device_id,
            "name": str(row["name"] or ""),
            "display_name": str(row["name"] or row["hostname"] or device_id),
            "hostname": str(row["hostname"] or ""),
            "firmware": str(row["firmware"] or ""),
            "source": str(row["source"] or "self"),
            "has_config": bool(str(row["token_enc"] or "").strip()),
        }
        return {
            "device": device_summary,
            "onboarding": check,
            "bundle": {
                "download_url": f"/api/devices/{device_id}/bundle",
                "filename": f"tsb-switch-{device_id}.zip",
                "note": "部署包复用既有 bundle 接口（门禁与审计 device.bundle.download 沿用）；文件大小/哈希在下载后可得。",
            },
            "config": {
                "has_config": device_summary["has_config"],
                "real_config_url": f"/api/devices/{device_id}/config",
                "note": "含真实 token 的既有配置仅管理员可下载；向导模板不回显 token 或 token 哈希。",
            },
        }

    @app.get("/api/devices/{device_id}/onboarding/conf")
    def api_device_onboarding_conf(device_id: str, request: Request) -> Response:
        # 向导占位 conf 模板下载：管理员门禁；内容只含占位 token，不输出真实凭据；留痕审计。
        _require_admin(request)
        svc: DeviceService = request.app.state.devices
        svc.get_device(device_id)  # 不存在 → 404
        conf_text = render_conf_template(
            platform_url=resolved.public_base_url.rstrip("/"),
            device_id=device_id,
        )
        _audit_device_download(request, "device.onboarding_conf_download", device_id)
        return Response(
            content=conf_text,
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="remote.conf.template"',
                "Cache-Control": "no-store",
            },
        )

    @app.delete("/api/devices/{device_id}")
    async def api_device_delete(device_id: str, request: Request) -> dict[str, Any]:
        _require_admin(request)
        payload = await _json_body(request)
        svc: DeviceService = request.app.state.devices
        return svc.delete_device(device_id, payload.get("confirm"))

    @app.get("/api/device-assets")
    def api_device_assets(request: Request) -> dict[str, Any]:
        _require_admin(request)
        svc: DeviceService = request.app.state.devices
        return svc.list_assets()

    @app.get("/api/device-assets/{file}")
    def api_device_asset_download(file: str, request: Request) -> Response:
        _require_admin(request)
        svc: DeviceService = request.app.state.devices
        path, _label, mime = svc.asset_file(file)
        return Response(
            content=path.read_bytes(),
            media_type=mime,
            headers={
                "Content-Disposition": f'attachment; filename="{file}"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/devices/{device_id}/tasks")
    def api_device_history(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_view(request, device_id)
        return {"items": request.app.state.devices.device_tasks(device_id)}

    @app.get("/api/devices/{device_id}/apps")
    def api_device_apps(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_view(request, device_id)
        return request.app.state.devices.device_apps(device_id)

    @app.get("/api/devices/{device_id}/apps/library")
    def api_device_app_library(device_id: str, request: Request) -> dict[str, Any]:
        # F2 应用库：搜索 / 类型筛选 / 排序 / 分页；只读身份可查看（view 权限）。
        _require_device_view(request, device_id)
        svc: DeviceService = request.app.state.devices
        def _int_param(name: str, default: int) -> int:
            raw = request.query_params.get(name)
            if raw is None or raw == "":
                return default
            try:
                return int(raw)
            except ValueError as cause:
                raise ApiError(400, "TSB_INVALID_REQUEST", f"{name} 须为整数") from cause
        return svc.device_app_library(
            device_id,
            query=request.query_params.get("q", ""),
            sort=request.query_params.get("sort", "title_id"),
            order=request.query_params.get("order", "asc"),
            type_filter=request.query_params.get("type", "all"),
            page=_int_param("page", 1),
            page_size=_int_param("page_size", 200),
        )

    @app.get("/api/devices/{device_id}/apps/export")
    def api_device_app_export(device_id: str, request: Request) -> Response:
        # F2 应用清单导出：JSON / CSV；只读身份可导出，不下发命令、不写设备。
        _require_device_view(request, device_id)
        svc: DeviceService = request.app.state.devices
        fmt = (request.query_params.get("format") or "json").lower()
        if fmt not in ("json", "csv"):
            raise ApiError(400, "TSB_INVALID_REQUEST", "format 须为 json 或 csv")
        body, filename, mime = svc.device_app_export(
            device_id,
            fmt=fmt,
            query=request.query_params.get("q", ""),
            type_filter=request.query_params.get("type", "all"),
        )
        _audit_device_download(request, "device.app_library_export", device_id)
        return Response(
            content=body,
            media_type=mime,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/devices/{device_id}/activity")
    def api_device_activity(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_view(request, device_id)
        svc: DeviceService = request.app.state.devices
        raw_limit = request.query_params.get("limit")
        try:
            limit = int(raw_limit) if raw_limit else 20
        except ValueError as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "limit 须为整数") from cause
        return svc.device_activity(device_id, limit)

    @app.get("/api/devices/{device_id}/diagnostic-pack")
    def api_device_diagnostic_pack(device_id: str, request: Request) -> Response:
        # F1/G1 设备一键诊断包：只读汇总平台侧数据；G1 经既有只读任务协议实时抓取 sys25.log 尾部，
        # 离线/超时/失败降级 warning，脱敏 ZIP（或 ?format=json）；不下发写命令、不写/删设备、不重启设备。
        # ?await_log=true 时实时抓取放宽到 60s 预算；普通导出优先携带后台刷新沉淀的脱敏缓存。
        _require_device_diagnostic(request, device_id)
        svc: DeviceService = request.app.state.devices
        svc.get_device(device_id)  # 不存在 → 404
        _audit_device_download(request, "device.diagnostic_pack", device_id)
        await_log = request.query_params.get("await_log", "").lower() in ("1", "true", "on")
        pack = build_pack(
            devices=svc,
            observability=request.app.state.observability,
            resolved=resolved,
            device_id=device_id,
            now=int(time.time()),
            log_dir=resolved.data_root / "diagnostic-logs",
            log_fetcher=lambda **kwargs: svc.read_device_log_tail(device_id, **kwargs),
            await_log=await_log,
            log_cache=diag_log_cache.status(device_id),
            log_warmer=lambda dev: _kick_diag_log_refresh(svc, dev),
        )
        if (request.query_params.get("format") or "zip").lower() == "json":
            return JSONResponse(pack)
        body = build_zip(pack)
        return Response(
            content=body,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="tsb-diag-{device_id}.zip"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/devices/{device_id}/diagnostic-pack/log-refresh", status_code=202)
    def api_device_log_refresh(device_id: str, request: Request) -> JSONResponse:
        # G1 收口：后台异步刷新设备 sys25.log 脱敏缓存；只读身份不可访问。后台线程只读 LS→GET，
        # 不下发写命令、不写/删设备、不重启设备；成功结果脱敏后入进程内缓存。
        _require_device_diagnostic(request, device_id)
        svc: DeviceService = request.app.state.devices
        svc.get_device(device_id)  # 不存在 → 404
        if diag_log_cache.is_pending(device_id):
            return JSONResponse({"status": "pending", "message": "日志刷新任务在途。"}, status_code=409)
        _kick_diag_log_refresh(svc, device_id)
        return JSONResponse({"status": "pending", "message": "后台开始抓取诊断日志。"}, status_code=202)

    @app.get("/api/devices/{device_id}/diagnostic-pack/log-refresh")
    def api_device_log_refresh_status(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_diagnostic(request, device_id)
        svc: DeviceService = request.app.state.devices
        svc.get_device(device_id)  # 不存在 → 404
        return diag_log_cache.status(device_id)

    @app.post("/api/devices/{device_id}/dispatch", status_code=201)
    async def api_device_dispatch(device_id: str, request: Request) -> dict[str, Any]:
        payload = await _json_body(request)
        action = str(payload.get("action", "install") or "install")
        if action in _INTERNAL_ACTIONS:
            raise ApiError(400, "TSB_INVALID_REQUEST", "该动作不对外开放")
        perm = ACTION_PERMISSION.get(action, VIEW)
        _require_device_perm(request, device_id, perm)
        limit_key = {INSTALL: "device.install", DANGER: "device.danger"}.get(perm, "device.dispatch")
        _rate_limit(limit_key, request, device_id)
        svc: DeviceService = request.app.state.devices
        task = svc.dispatch(
            device_id=device_id,
            action=action,
            title_id=payload.get("title_id", ""),
            title=payload.get("title", ""),
            nsp_url=payload.get("nsp_url", ""),
            params=payload.get("params"),
            confirmed=payload.get("confirmed", False),
        )
        return {"task": task}

    @app.post("/api/devices/{device_id}/tasks/{task_id}/retry")
    async def api_device_retry_task(device_id: str, task_id: int, request: Request) -> dict[str, Any]:
        _require_device_perm(request, device_id, INSTALL)
        _rate_limit("device.install", request, device_id)
        payload = await _json_body(request)
        svc: DeviceService = request.app.state.devices
        identity = getattr(request.state, "identity", None)
        actor = str(getattr(identity, "email", "") or getattr(identity, "user_id", "") or "")
        task = svc.retry_task(
            device_id=device_id,
            task_pk=task_id,
            confirmed=payload.get("confirmed", False),
            actor=actor,
        )
        return {"task": task}

    # —— D1：设备文件传输（upload=设备→平台，download=平台→设备） ——
    # 注意：设备自鉴权路径（/me/...）须声明在 {device_id} 形参路由之前，避免被泛化路由截获。

    @app.get("/api/devices/me/transfers")
    def api_device_pending_transfers(request: Request) -> dict[str, Any]:
        svc, dev = _authenticate_device(request)
        return {"items": svc.device_pending_transfers(dev["device_id"])}

    @app.post("/api/devices/me/transfers/{transfer_id}/report")
    async def api_device_transfer_report(transfer_id: int, request: Request) -> dict[str, Any]:
        svc, dev = _authenticate_device(request)
        payload = await _json_body(request)
        return svc.report_transfer(
            transfer_id=transfer_id,
            device_id=dev["device_id"],
            state=payload.get("state", ""),
            progress=payload.get("progress", 0),
            size=payload.get("size", 0),
            sha256=str(payload.get("sha256") or ""),
            result_msg=str(payload.get("result_msg") or ""),
        )

    @app.post("/api/devices/me/transfers/{transfer_id}/upload")
    async def api_device_transfer_upload_chunk(
        transfer_id: int, request: Request
    ) -> dict[str, Any]:
        svc, dev = _authenticate_device(request)
        raw_offset = request.query_params.get("offset", "")
        try:
            offset = int(raw_offset)
        except (TypeError, ValueError) as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "offset 须为非负整数") from cause
        body = await _read_limited_body(
            request,
            MAX_CHUNK_BYTES,
            "TSB_TRANSFER_CHUNK_TOO_LARGE",
            "单个分片不能超过 16 MiB",
        )
        return svc.append_transfer_chunk(transfer_id, dev["device_id"], offset, body)

    @app.get("/api/devices/me/transfers/{transfer_id}/file")
    def api_device_transfer_file(transfer_id: int, request: Request) -> Response:
        svc, dev = _authenticate_device(request)
        path, file_name, _size = svc.transfer_staged_file(transfer_id, dev["device_id"])
        return _stream_file(path, file_name, request.headers.get("range") or "")

    def _stream_file(
        path: Path, file_name: str, range_header: str
    ) -> Response:
        size = path.stat().st_size
        start = 0
        end = max(0, size - 1)
        status_code = 200
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if match and size > 0:
            raw_start, raw_end = match.group(1), match.group(2)
            if raw_start:
                start = int(raw_start)
                if raw_end:
                    end = min(int(raw_end), size - 1)
            else:
                suffix = int(raw_end or "0")
                start = max(0, size - suffix)
            if start >= size or start > end:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
            status_code = 206
        length = end - start + 1

        def _iter() -> Iterator[bytes]:
            with path.open("rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        headers = {
            "Content-Length": str(length),
            "Accept-Ranges": "bytes",
            "Content-Disposition": f'inline; filename="{file_name}"',
            "Cache-Control": "no-store",
        }
        if status_code == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        return StreamingResponse(
            _iter(), status_code=status_code, media_type="application/octet-stream", headers=headers
        )

    @app.get("/api/devices/{device_id}/transfers")
    def api_device_transfers(device_id: str, request: Request) -> dict[str, Any]:
        # 只读身份可查看传输记录（与设备任务历史同口径）；创建/取消/暂存写操作另走 _require_admin。
        _require_device_view(request, device_id)
        return {"items": request.app.state.devices.list_transfers(device_id)}

    @app.post("/api/devices/{device_id}/transfers", status_code=201)
    async def api_device_transfer_create(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_perm(request, device_id, TRANSFER)
        _rate_limit("device.transfer_write", request, device_id)
        payload = await _json_body(request)
        svc: DeviceService = request.app.state.devices
        identity = getattr(request.state, "identity", None)
        created_by = str(
            getattr(identity, "email", "") or getattr(identity, "user_id", "") or ""
        )
        return svc.create_transfer(
            device_id=device_id,
            direction=payload.get("direction", ""),
            device_path=payload.get("device_path", ""),
            file_name=str(payload.get("file_name") or ""),
            confirmed=payload.get("confirmed", False),
            created_by=created_by,
        )

    @app.put("/api/devices/{device_id}/transfers/{transfer_id}/staging")
    async def api_device_transfer_stage_chunk(
        device_id: str, transfer_id: int, request: Request
    ) -> dict[str, Any]:
        _require_device_perm(request, device_id, TRANSFER)
        _rate_limit("device.transfer_write", request, device_id)
        raw_offset = request.query_params.get("offset", "")
        try:
            offset = int(raw_offset)
        except (TypeError, ValueError) as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "offset 须为非负整数") from cause
        body = await _read_limited_body(
            request,
            MAX_CHUNK_BYTES,
            "TSB_TRANSFER_CHUNK_TOO_LARGE",
            "单个分片不能超过 16 MiB",
        )
        svc: DeviceService = request.app.state.devices
        return svc.stage_download_file(transfer_id, device_id, offset, body)

    @app.post("/api/devices/{device_id}/transfers/{transfer_id}/stage/complete")
    def api_device_transfer_stage_complete(
        device_id: str, transfer_id: int, request: Request
    ) -> dict[str, Any]:
        _require_device_perm(request, device_id, TRANSFER)
        _rate_limit("device.transfer_write", request, device_id)
        svc: DeviceService = request.app.state.devices
        return svc.complete_download_stage(transfer_id, device_id)

    @app.post("/api/devices/{device_id}/transfers/clear-finished")
    async def api_device_transfer_clear_finished(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_perm(request, device_id, DANGER)
        _rate_limit("device.transfer_write", request, device_id)
        payload = await _json_body(request)
        svc: DeviceService = request.app.state.devices
        return svc.clear_finished_transfers(device_id, payload.get("confirmed", False))

    @app.post("/api/devices/{device_id}/transfers/{transfer_id}/cancel")
    async def api_device_transfer_cancel(device_id: str, transfer_id: int, request: Request) -> dict[str, Any]:
        _require_device_perm(request, device_id, TRANSFER)
        _rate_limit("device.transfer_write", request, device_id)
        payload = await _json_body(request)
        svc: DeviceService = request.app.state.devices
        return svc.cancel_transfer(transfer_id, device_id, payload.get("confirmed", False))

    @app.get("/api/devices/{device_id}/transfers/{transfer_id}/download")
    def api_device_transfer_download(device_id: str, transfer_id: int, request: Request) -> Response:
        _require_admin(request)
        svc: DeviceService = request.app.state.devices
        path, file_name, _size = svc.transfer_uploaded_file(transfer_id, device_id)
        _audit_device_download(request, "device.transfer.download", f"{device_id}/{transfer_id}")
        return _stream_file(path, file_name, request.headers.get("range") or "")

    # —— G3：设备媒体素材增量同步（平台侧；设备端只读/下载，清理仅平台归档副本） ——

    @app.get("/api/devices/{device_id}/media-sync")
    def api_device_media_sync_status(device_id: str, request: Request) -> dict[str, Any]:
        # 只读身份可查看同步状态 / 游标 / 清单。
        _require_device_view(request, device_id)
        media: MediaSyncService = request.app.state.media_sync
        return media.get_status(device_id)

    @app.post("/api/devices/{device_id}/media-sync", status_code=202)
    async def api_device_media_sync_run(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_perm(request, device_id, TRANSFER)
        _rate_limit("device.transfer_write", request, device_id)
        payload = await _optional_json_body(request)
        identity = getattr(request.state, "identity", None)
        actor = str(getattr(identity, "email", "") or getattr(identity, "user_id", "") or "")
        media: MediaSyncService = request.app.state.media_sync
        return media.start_sync(
            device_id,
            actor=actor,
            subdir=str(payload.get("subdir") or ""),
            limit=payload.get("limit"),
        )

    @app.post("/api/devices/{device_id}/media-sync/cleanup")
    async def api_device_media_sync_cleanup(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_perm(request, device_id, TRANSFER)
        _rate_limit("device.transfer_write", request, device_id)
        payload = await _json_body(request)
        identity = getattr(request.state, "identity", None)
        actor = str(getattr(identity, "email", "") or getattr(identity, "user_id", "") or "")
        media: MediaSyncService = request.app.state.media_sync
        return media.cleanup_archive(device_id, payload.get("confirmed", False), actor=actor)

    @app.get("/api/devices/{device_id}/media-sync/items/{item_id}/download")
    def api_device_media_sync_download(device_id: str, item_id: int, request: Request) -> Response:
        _require_device_view(request, device_id)
        media: MediaSyncService = request.app.state.media_sync
        path, file_name, _size = media.archived_file(device_id, item_id)
        _audit_device_download(request, "device.media_sync.download", f"{device_id}/{item_id}")
        return _stream_file(path, file_name, request.headers.get("range") or "")

    @app.get("/api/device-download-jobs")
    def api_device_download_jobs(request: Request) -> dict[str, Any]:
        _require_admin(request)
        device_id = (request.query_params.get("device_id") or "").strip() or None
        if device_id is not None:
            _require_device_view(request, device_id)
        svc: DeviceService = request.app.state.devices
        return {"items": svc.list_download_jobs(device_id)}

    @app.get("/api/device-download-jobs/{job_id}/timeline")
    def api_device_download_job_timeline(job_id: int, request: Request) -> dict[str, Any]:
        # I1 任务时间线：只读，权限同任务视图（admin bypass；ACL view 可见；未配置沿用现状）。
        svc: DeviceService = request.app.state.devices
        device_id = svc.download_job_device_id(job_id)
        _require_device_view(request, device_id)
        return svc.download_job_timeline(job_id)

    @app.post("/api/device-download-jobs/{job_id}/retry")
    def api_device_download_job_retry(job_id: int, request: Request) -> dict[str, Any]:
        svc: DeviceService = request.app.state.devices
        device_id = svc.download_job_device_id(job_id)
        _require_device_perm(request, device_id, INSTALL)
        _rate_limit("device.install", request, device_id)
        return {"job": svc.retry_convert_job(job_id)}

    @app.post("/api/devices/{device_id}/magnet", status_code=201)
    async def api_device_magnet(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_perm(request, device_id, INSTALL)
        _rate_limit("device.install", request, device_id)
        payload = await _json_body(request)
        svc: DeviceService = request.app.state.devices
        return svc.queue_magnet_job(device_id, payload)

    # —— E2：合集一键安装（base + patch + DLC），编排复用既有下载/转换/票据/安装链路 ——

    def _bundle_actor(request: Request) -> str:
        identity = getattr(request.state, "identity", None)
        return str(getattr(identity, "email", "") or getattr(identity, "user_id", "") or "")

    @app.get("/api/devices/{device_id}/bundles")
    def api_device_bundles(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_view(request, device_id)
        svc: BundleService = request.app.state.bundles
        return {"items": svc.list_bundles(device_id)}

    @app.post("/api/devices/{device_id}/bundles/preview")
    async def api_device_bundle_preview(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_perm(request, device_id, INSTALL)
        _rate_limit("device.bundle_write", request, device_id)
        svc: BundleService = request.app.state.bundles
        payload = await _json_body(request)
        return svc.preview(device_id, payload)

    @app.post("/api/devices/{device_id}/bundles", status_code=201)
    async def api_device_bundle_create(device_id: str, request: Request) -> dict[str, Any]:
        _require_device_perm(request, device_id, INSTALL)
        _rate_limit("device.bundle_write", request, device_id)
        svc: BundleService = request.app.state.bundles
        payload = await _json_body(request)
        bundle = svc.create_bundle(device_id, payload, actor=_bundle_actor(request))
        return JSONResponse(status_code=201, content={"bundle": bundle})

    @app.get("/api/devices/{device_id}/bundles/{bundle_id}")
    def api_device_bundle_detail(device_id: str, bundle_id: int, request: Request) -> dict[str, Any]:
        _require_device_view(request, device_id)
        svc: BundleService = request.app.state.bundles
        bundle = svc.get_bundle(bundle_id)
        if bundle["device_id"] != device_id:
            raise ApiError(404, "TSB_BUNDLE_NOT_FOUND", "合集任务不存在")
        return {"bundle": bundle}

    @app.post("/api/devices/{device_id}/bundles/{bundle_id}/cancel")
    async def api_device_bundle_cancel(device_id: str, bundle_id: int, request: Request) -> dict[str, Any]:
        _require_device_perm(request, device_id, DANGER)
        _rate_limit("device.bundle_write", request, device_id)
        svc: BundleService = request.app.state.bundles
        payload = await _json_body(request)
        bundle = svc.cancel_bundle(
            bundle_id, device_id, payload.get("confirmed", False), actor=_bundle_actor(request)
        )
        return {"bundle": bundle}

    @app.post("/api/devices/{device_id}/bundles/{bundle_id}/retry")
    async def api_device_bundle_retry(device_id: str, bundle_id: int, request: Request) -> dict[str, Any]:
        _require_device_perm(request, device_id, INSTALL)
        _rate_limit("device.bundle_write", request, device_id)
        svc: BundleService = request.app.state.bundles
        payload = await _json_body(request)
        bundle = svc.retry_bundle(
            bundle_id, device_id, item_id=None, confirmed=payload.get("confirmed", False), actor=_bundle_actor(request)
        )
        return {"bundle": bundle}

    @app.post("/api/devices/{device_id}/bundles/{bundle_id}/items/{item_id}/retry")
    async def api_device_bundle_item_retry(
        device_id: str, bundle_id: int, item_id: int, request: Request
    ) -> dict[str, Any]:
        _require_device_perm(request, device_id, INSTALL)
        _rate_limit("device.bundle_write", request, device_id)
        svc: BundleService = request.app.state.bundles
        payload = await _json_body(request)
        bundle = svc.retry_bundle(
            bundle_id, device_id, item_id=item_id, confirmed=payload.get("confirmed", False), actor=_bundle_actor(request)
        )
        return {"bundle": bundle}

    @app.post("/api/devices/{device_id}/bundles/{bundle_id}/items/{item_id}/review")
    async def api_device_bundle_item_review(
        device_id: str, bundle_id: int, item_id: int, request: Request
    ) -> dict[str, Any]:
        _require_device_perm(request, device_id, INSTALL)
        _rate_limit("device.bundle_write", request, device_id)
        svc: BundleService = request.app.state.bundles
        payload = await _json_body(request)
        bundle = svc.review_item(
            bundle_id,
            device_id,
            item_id,
            decision=str(payload.get("decision") or ""),
            confirmed=payload.get("confirmed", False),
            actor=_bundle_actor(request),
        )
        return {"bundle": bundle}

    # —— E5：单设备 ACL 管理（仅管理员；授权对象只存邮箱/用户标识，不存凭据） ——

    @app.get("/api/devices/{device_id}/acl")
    def api_device_acl_list(device_id: str, request: Request) -> dict[str, Any]:
        _require_admin(request)
        request.app.state.devices.get_device(device_id)  # 不存在 → 404
        svc: AclService = request.app.state.acl
        return {"items": svc.list_for_device(device_id)}

    @app.put("/api/devices/{device_id}/acl")
    async def api_device_acl_upsert(device_id: str, request: Request) -> dict[str, Any]:
        _require_admin(request)
        request.app.state.devices.get_device(device_id)
        payload = await _json_body(request)
        svc: AclService = request.app.state.acl
        identity = getattr(request.state, "identity", None)
        actor = str(getattr(identity, "email", "") or getattr(identity, "user_id", "") or "")
        entry = svc.grant(
            device_id,
            payload.get("actor_kind"),
            payload.get("actor_key"),
            payload.get("permissions"),
            actor=actor,
        )
        record_event(
            resolved.db_path,
            action="device.acl.update",
            method="PUT",
            path=request.url.path,
            target=device_id,
            status_code=200,
            actor_email=str(getattr(identity, "email", "") or ""),
            actor_user_id=str(getattr(identity, "user_id", "") or ""),
            actor_role="admin",
            detail=f"grant {entry['actor_kind']}:{entry['actor_key']} -> {','.join(entry['permissions'])}",
        )
        return {"entry": entry}

    @app.delete("/api/devices/{device_id}/acl/{entry_id}")
    def api_device_acl_revoke(device_id: str, entry_id: str, request: Request) -> dict[str, Any]:
        _require_admin(request)
        request.app.state.devices.get_device(device_id)
        svc: AclService = request.app.state.acl
        if not svc.revoke(entry_id, device_id):
            raise ApiError(404, "TSB_ACL_NOT_FOUND", "ACL 条目不存在")
        identity = getattr(request.state, "identity", None)
        record_event(
            resolved.db_path,
            action="device.acl.revoke",
            method="DELETE",
            path=request.url.path,
            target=device_id,
            status_code=200,
            actor_email=str(getattr(identity, "email", "") or ""),
            actor_user_id=str(getattr(identity, "user_id", "") or ""),
            actor_role="admin",
            detail=f"revoke acl#{entry_id}",
        )
        return {"revoked": str(entry_id)}

    @app.get("/api/device-downloads/{ticket}")
    def api_device_download_file(ticket: str, request: Request) -> Response:
        svc: DeviceService = request.app.state.devices
        path, file_name, size = svc.ticket_file(ticket)
        range_header = (request.headers.get("range") or "").strip()
        start = 0
        end = max(0, size - 1)
        status_code = 200
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
        if match and size > 0:
            raw_start, raw_end = match.group(1), match.group(2)
            if raw_start:
                start = int(raw_start)
                if raw_end:
                    end = min(int(raw_end), size - 1)
            else:
                suffix = int(raw_end or "0")
                start = max(0, size - suffix)
            if start >= size or start > end:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
            status_code = 206
        length = end - start + 1
        def _iter() -> Iterator[bytes]:
            with path.open("rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
        headers = {
            "Content-Length": str(length),
            "Accept-Ranges": "bytes",
            "Content-Disposition": f'inline; filename="{file_name}"',
            "Cache-Control": "no-store",
        }
        if status_code == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        return StreamingResponse(_iter(), status_code=status_code, media_type="application/octet-stream", headers=headers)

    # —— 页面与公开分享 ——

    def _index_html() -> str | None:
        index_path = resolved.frontend_dir / "index.html"
        if not index_path.is_file():
            return None
        try:
            return index_path.read_text(encoding="utf-8")
        except OSError:
            return None

    @app.get("/", response_class=HTMLResponse)
    def landing_page() -> HTMLResponse:
        index = _index_html()
        if index is not None:
            return HTMLResponse(index, headers={"Cache-Control": "no-cache"})
        return HTMLResponse(render_landing_page(), headers={"Cache-Control": "no-store"})

    def _static_asset(asset_path: str, *, head_only: bool) -> Response:
        assets_dir = (resolved.frontend_dir / "assets").resolve(strict=False)
        candidate = (assets_dir / asset_path).resolve(strict=False)
        if candidate != assets_dir and assets_dir not in candidate.parents:
            raise ApiError(404, "TSB_NOT_FOUND", "静态资源不存在")
        if not candidate.is_file():
            raise ApiError(404, "TSB_NOT_FOUND", "静态资源不存在")
        suffix = candidate.suffix.lower()
        media_type = {
            ".js": "text/javascript; charset=utf-8",
            ".mjs": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".woff2": "font/woff2",
            ".woff": "font/woff",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".ico": "image/x-icon",
            ".map": "application/json; charset=utf-8",
        }.get(suffix) or (mimetypes.guess_type(candidate.name)[0] or "application/octet-stream")
        headers = {"Cache-Control": "public, max-age=31536000, immutable"}
        if head_only:
            headers["Content-Length"] = str(candidate.stat().st_size)
            return Response(content=b"", media_type=media_type, headers=headers)
        return Response(content=candidate.read_bytes(), media_type=media_type, headers=headers)

    @app.get("/assets/{asset_path:path}")
    def static_asset(asset_path: str) -> Response:
        return _static_asset(asset_path, head_only=False)

    @app.head("/assets/{asset_path:path}")
    def head_static_asset(asset_path: str) -> Response:
        return _static_asset(asset_path, head_only=True)

    def _spa_index() -> HTMLResponse:
        index = _index_html()
        if index is None:
            raise ApiError(404, "TSB_NOT_FOUND", "前端页面尚未构建")
        return HTMLResponse(index, headers={"Cache-Control": "no-cache"})

    @app.get("/login", response_class=HTMLResponse)
    def spa_login() -> HTMLResponse:
        return _spa_index()

    @app.get("/games", response_class=HTMLResponse)
    def spa_games() -> HTMLResponse:
        return _spa_index()

    @app.get("/tasks", response_class=HTMLResponse)
    def spa_tasks() -> HTMLResponse:
        return _spa_index()

    @app.get("/shares", response_class=HTMLResponse)
    def spa_shares() -> HTMLResponse:
        return _spa_index()

    @app.get("/sources", response_class=HTMLResponse)
    def spa_sources() -> HTMLResponse:
        return _spa_index()

    @app.get("/publish", response_class=HTMLResponse)
    def spa_publish() -> HTMLResponse:
        return _spa_index()

    @app.get("/library", response_class=HTMLResponse)
    def spa_library() -> HTMLResponse:
        return _spa_index()

    @app.get("/settings", response_class=HTMLResponse)
    def spa_settings() -> HTMLResponse:
        return _spa_index()

    @app.get("/devices", response_class=HTMLResponse)
    def spa_devices() -> HTMLResponse:
        return _spa_index()

    @app.get("/audit", response_class=HTMLResponse)
    def spa_audit() -> HTMLResponse:
        return _spa_index()

    @app.get("/s/{token}", response_class=HTMLResponse)
    def share_page(token: str, request: Request) -> HTMLResponse:
        if not _SHARE_TOKEN_PATTERN.fullmatch(token):
            raise ApiError(404, "TSB_SHARE_NOT_FOUND", "分享不存在")
        share_service: ShareService = request.app.state.shares
        task_service: TaskService = request.app.state.tasks
        share_row, task_row = share_service.resolve_share(token)
        if not share_service.share_password_verified(share_row, request.cookies):
            html = render_share_password_form(token)
            return HTMLResponse(html, headers={"Cache-Control": "no-store"})
        task_view = task_service.get_task(int(task_row["id"]))
        files = share_service.list_task_files(task_row)
        share_service.record_share_hit(int(share_row["id"]))
        context = {"task": task_view, "files": files, "share": share_row}
        html = render_share_page(token, context)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.post("/s/{token}/verify")
    async def share_verify(token: str, request: Request) -> Response:
        if not _SHARE_TOKEN_PATTERN.fullmatch(token):
            raise ApiError(404, "TSB_SHARE_NOT_FOUND", "分享不存在")
        share_service: ShareService = request.app.state.shares
        share_row, _task_row = share_service.resolve_share(token)
        content_type = (request.headers.get("content-type") or "").lower()
        raw_body = await request.body()
        wants_json = "application/json" in content_type
        password: Any = None
        if wants_json:
            try:
                payload = json.loads(raw_body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError) as cause:
                raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为合法 JSON") from cause
            if not isinstance(payload, dict):
                raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为 JSON 对象")
            password = payload.get("password")
        else:
            form = parse_qs(raw_body.decode("utf-8", "replace"), keep_blank_values=True)
            values = form.get("password")
            password = values[0] if values else ""
        if not share_row.get("password_hash"):
            if wants_json:
                return JSONResponse({"verified": True, "password_required": False})
            return RedirectResponse(url=f"/s/{token}", status_code=303)
        if share_service.pwd_is_locked(token):
            if wants_json:
                raise ApiError(429, "TSB_SHARE_PASSWORD_LOCKED", "失败尝试过多，请稍后再试")
            return HTMLResponse(
                render_share_password_form(token, locked=True),
                status_code=429,
                headers={"Cache-Control": "no-store"},
            )
        if not share_service.verify_share_password(share_row, password):
            share_service.pwd_record_failure(token)
            if wants_json:
                raise ApiError(401, "TSB_SHARE_PASSWORD_INVALID", "访问密码不正确")
            html = render_share_password_form(token, error=True)
            return HTMLResponse(
                html, status_code=401, headers={"Cache-Control": "no-store"}
            )
        share_service.pwd_reset(token)
        cookie_name = share_cookie_name(token)
        cookie_value = share_service.share_cookie_value(
            token, str(share_row["password_hash"])
        )
        forwarded = (
            (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        )
        secure_cookie = request.url.scheme == "https" or forwarded == "https"
        if wants_json:
            response: Response = JSONResponse(
                {"verified": True, "password_required": True}
            )
        else:
            response = RedirectResponse(url=f"/s/{token}", status_code=303)
        response.set_cookie(
            cookie_name,
            cookie_value,
            max_age=7 * 86400,
            path=f"/s/{token}",
            httponly=True,
            samesite="lax",
            secure=secure_cookie,
        )
        return response

    def _download(token: str, raw_path: str, request: Request, *, head_only: bool):  # type: ignore[no-untyped-def]
        share_service: ShareService = request.app.state.shares
        plan = share_service.build_download_plan(
            token,
            raw_path,
            request.headers,
            cookies=request.cookies,
            count_download=not head_only,
        )
        if head_only:
            return Response(
                content=b"", status_code=plan.status, headers=plan.headers, media_type=None
            )
        download_limit = plan.download_limit

        def stream() -> Iterator[bytes]:
            sent = 0
            started_at = time.monotonic()
            try:
                with plan.path.open("rb") as handle:
                    handle.seek(plan.start)
                    remaining = plan.length
                    while remaining > 0:
                        chunk = handle.read(min(_CHUNK_SIZE, remaining))
                        if not chunk:
                            break
                        sent += len(chunk)
                        remaining -= len(chunk)
                        if download_limit > 0:
                            expected = sent / download_limit
                            elapsed = time.monotonic() - started_at
                            if expected > elapsed:
                                time.sleep(expected - elapsed)
                        yield chunk
            finally:
                share_service.record_traffic(plan.share_id, sent)
                share_service.release(plan.token)

        return StreamingResponse(
            stream(), status_code=plan.status, headers=plan.headers, media_type=None
        )

    @app.get("/s/{token}/{raw_path:path}")
    def download_file(token: str, raw_path: str, request: Request) -> Response:
        return _download(token, raw_path, request, head_only=False)

    @app.head("/s/{token}/{raw_path:path}")
    def head_download_file(token: str, raw_path: str, request: Request) -> Response:
        return _download(token, raw_path, request, head_only=True)

    # —— WebSocket 实时快照（S6）：每 1 秒推送任务/系统/目录摘要 ——

    def _ws_snapshot() -> dict[str, Any]:
        task_service: TaskService = app.state.tasks
        try:
            tasks = task_service.list_tasks()
        except Exception:
            tasks = []
        try:
            system = task_service.system_stats()
        except Exception:
            system = {}
        sources: list[dict[str, Any]] = []
        catalog_meta: dict[str, Any] | None = None
        conn = connect(resolved.db_path)
        try:
            rows = conn.execute(
                "SELECT id, name, last_status, last_synced_at, last_count, last_error "
                "FROM catalog_sources ORDER BY priority ASC, id ASC"
            ).fetchall()
            sources = [dict(row) for row in rows]
            meta = conn.execute(
                "SELECT catalog_version, built_at, item_count FROM catalog_meta WHERE id = 1"
            ).fetchone()
            if meta is not None:
                catalog_meta = dict(meta)
        except Exception:
            pass
        finally:
            conn.close()
        return {
            "type": "snapshot",
            "ts": int(time.time()),
            "system": system,
            "tasks": tasks,
            "catalog": {"meta": catalog_meta, "sources": sources},
        }

    @app.websocket("/api/ws")
    async def api_ws(websocket: WebSocket) -> None:
        raw_path = websocket.scope.get("raw_path")
        if isinstance(raw_path, (bytes, bytearray)) and raw_path:
            path_value = bytes(raw_path).decode("latin-1")
        else:
            path_value = str(websocket.scope.get("path") or "/")
        raw_query = websocket.scope.get("query_string") or b""
        target = (
            f"{path_value}?{bytes(raw_query).decode('latin-1')}"
            if isinstance(raw_query, (bytes, bytearray)) and raw_query
            else path_value
        )
        if standalone:
            token = websocket.cookies.get(SESSION_COOKIE_NAME)
            if verify_session_token(token, resolved.session_secret) is None:
                await websocket.close(code=1008)
                return
        else:
            try:
                verify_gateway_request(
                    method="GET",
                    path_with_query=target,
                    headers=websocket.headers,
                    secret=resolved.gateway_secret,
                    max_skew_sec=resolved.gateway_max_skew_sec,
                )
            except ApiError:
                await websocket.close(code=1008)
                return
        await websocket.accept()

        async def sender() -> None:
            try:
                while True:
                    snapshot = await asyncio.to_thread(_ws_snapshot)
                    await websocket.send_json(snapshot)
                    await asyncio.sleep(1.0)
            except (WebSocketDisconnect, RuntimeError):
                return

        async def receiver() -> None:
            try:
                while True:
                    await websocket.receive_text()
            except Exception:
                return

        send_task = asyncio.create_task(sender())
        recv_task = asyncio.create_task(receiver())
        try:
            done, pending = await asyncio.wait(
                {send_task, recv_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            for task in pending:
                try:
                    await task
                except BaseException:
                    pass
        except BaseException:
            pass
        finally:
            for task in (send_task, recv_task):
                if not task.done():
                    task.cancel()

    return app
