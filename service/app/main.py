"""FastAPI 入口：S1 骨架/网关签名 + M1 最小切片（任务、分享、最小页面、Range 下载）。

uvicorn 以工厂方式启动（`app.main:create_app --factory`）：`ADEP_GATEWAY_SECRET` 缺失/为空时在
`create_app()` 阶段 fail loud（进程退出非 0），不会接受任何请求。导入模块本身无环境依赖，便于单测。
"""

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Iterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .auth import verify_direct_base, verify_gateway_request
from .config import Settings, load_settings
from .db import connect, initialize_database
from .engine import TorrentEngine, create_engine
from .errors import ApiError
from .shares import ShareService
from .tasks import TaskService
from .web.share import render_landing_page, render_share_page, safe_direct_base_for_page

_SHARE_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_CHUNK_SIZE = 64 * 1024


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


def _error_response(
    status: int, code: str, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message}},
        headers=headers,
    )


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception as cause:
        raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为合法 JSON") from cause
    if not isinstance(payload, dict):
        raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为 JSON 对象")
    return payload


def create_app(settings: Settings | None = None, *, engine: TorrentEngine | None = None) -> FastAPI:
    """创建应用；未传 settings 时从环境变量/配置文件加载（缺 secret 抛 ConfigError）。"""
    resolved = settings if settings is not None else load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        initialize_database(resolved)
        active_engine: TorrentEngine = engine if engine is not None else create_engine(resolved)
        task_service = TaskService(resolved, active_engine)
        share_service = ShareService(resolved, task_service)
        app.state.engine = active_engine
        app.state.tasks = task_service
        app.state.shares = share_service
        task_service.restore_on_startup()
        try:
            yield
        finally:
            try:
                active_engine.close()
            except Exception:
                pass

    app = FastAPI(title="TorrentSeedBox", version=__version__, lifespan=lifespan)
    app.state.settings = resolved

    @app.middleware("http")
    async def gateway_auth_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
        path = request.url.path
        if _is_protected_api_path(path):
            try:
                identity = verify_gateway_request(
                    method=request.method,
                    path_with_query=origin_form_target(request.scope),
                    headers=request.headers,
                    secret=resolved.gateway_secret,
                    max_skew_sec=resolved.gateway_max_skew_sec,
                )
            except ApiError as exc:
                return _error_response(exc.status, exc.code, exc.message, exc.headers or None)
            request.state.gateway_identity = identity
        return await call_next(request)

    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return _error_response(exc.status, exc.code, exc.message, exc.headers or None)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "TSB_NOT_FOUND" if exc.status_code == 404 else "TSB_HTTP_ERROR"
        message = str(exc.detail) if exc.detail not in (None, "") else "请求失败"
        return _error_response(exc.status_code, code, message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return _error_response(422, "TSB_INVALID_REQUEST", "请求参数校验失败")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        conn = connect(resolved.db_path)
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        return {"status": "ok", "service": "torrentseedbox", "version": __version__}

    @app.get("/api/me")
    def api_me(request: Request) -> dict[str, object]:
        identity = getattr(request.state, "gateway_identity", None)
        if identity is None:
            # 中间件应已拦截；防御性兜底，避免内部调用绕过时泄露默认身份
            raise ApiError(401, "TSB_AUTH_MISSING", "缺少 Hub 网关身份签名头（X-Adep-*）")
        return {
            "authenticated": True,
            "user_id": identity.user_id,
            "email": identity.email,
            "service": identity.service,
            "permissions": {},
        }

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
    def api_delete_task(task_id: int, request: Request) -> dict[str, Any]:
        service: TaskService = request.app.state.tasks
        raw = (request.query_params.get("delete_data") or "false").strip().lower()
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
    def api_revoke_share(share_id: int, request: Request) -> dict[str, Any]:
        service: ShareService = request.app.state.shares
        return service.revoke_share(share_id, request.headers)

    # —— 系统统计（最小） ——

    @app.get("/api/system/stats")
    def api_system_stats(request: Request) -> dict[str, Any]:
        service: TaskService = request.app.state.tasks
        return service.system_stats()

    # —— 页面与公开分享 ——

    @app.get("/", response_class=HTMLResponse)
    def landing_page() -> HTMLResponse:
        return HTMLResponse(render_landing_page(), headers={"Cache-Control": "no-store"})

    @app.get("/s/{token}", response_class=HTMLResponse)
    def share_page(token: str, request: Request) -> HTMLResponse:
        if not _SHARE_TOKEN_PATTERN.fullmatch(token):
            raise ApiError(404, "TSB_SHARE_NOT_FOUND", "分享不存在")
        share_service: ShareService = request.app.state.shares
        task_service: TaskService = request.app.state.tasks
        share_row, task_row = share_service.resolve_share(token)
        task_view = task_service.get_task(int(task_row["id"]))
        files = share_service.list_task_files(task_row)
        direct_base = verify_direct_base(
            headers=request.headers,
            secret=resolved.gateway_secret,
            max_skew_sec=resolved.gateway_max_skew_sec,
        )
        share_service.record_share_hit(int(share_row["id"]))
        context = {"task": task_view, "files": files, "share": share_row}
        html = render_share_page(token, safe_direct_base_for_page(direct_base), context)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    def _download(token: str, raw_path: str, request: Request, *, head_only: bool):  # type: ignore[no-untyped-def]
        share_service: ShareService = request.app.state.shares
        plan = share_service.build_download_plan(
            token, raw_path, request.headers, count_download=not head_only
        )
        if head_only:
            return Response(
                content=b"", status_code=plan.status, headers=plan.headers, media_type=None
            )

        def stream() -> Iterator[bytes]:
            sent = 0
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
                        yield chunk
            finally:
                share_service.record_traffic(plan.share_id, sent)

        return StreamingResponse(
            stream(), status_code=plan.status, headers=plan.headers, media_type=None
        )

    @app.get("/s/{token}/{raw_path:path}")
    def download_file(token: str, raw_path: str, request: Request) -> Response:
        return _download(token, raw_path, request, head_only=False)

    @app.head("/s/{token}/{raw_path:path}")
    def head_download_file(token: str, raw_path: str, request: Request) -> Response:
        return _download(token, raw_path, request, head_only=True)

    return app
