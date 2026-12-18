"""FastAPI 入口（S1）：应用工厂 + 生命周期初始化 + `/api/*` 网关签名中间件。

uvicorn 以工厂方式启动（`app.main:create_app --factory`）：`ADEP_GATEWAY_SECRET` 缺失/为空时在
`create_app()` 阶段 fail loud（进程退出非 0），不会接受任何请求。导入模块本身无环境依赖，便于单测。
"""

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .auth import verify_direct_base, verify_gateway_request
from .config import Settings, load_settings
from .db import connect, initialize_database
from .errors import ApiError
from .web.share import render_landing_page, render_share_page, safe_direct_base_for_page

_SHARE_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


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


def _error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def create_app(settings: Settings | None = None) -> FastAPI:
    """创建应用；未传 settings 时从环境变量/配置文件加载（缺 secret 抛 ConfigError）。"""
    resolved = settings if settings is not None else load_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        initialize_database(resolved)
        yield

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
                return _error_response(exc.status, exc.code, exc.message)
            request.state.gateway_identity = identity
        return await call_next(request)

    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return _error_response(exc.status, exc.code, exc.message)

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

    @app.get("/", response_class=HTMLResponse)
    def landing_page() -> HTMLResponse:
        return HTMLResponse(render_landing_page())

    @app.get("/s/{token}", response_class=HTMLResponse)
    def share_page(token: str, request: Request) -> HTMLResponse:
        if not _SHARE_TOKEN_PATTERN.fullmatch(token):
            raise ApiError(404, "TSB_SHARE_NOT_FOUND", "分享不存在")
        direct_base = verify_direct_base(
            headers=request.headers,
            secret=resolved.gateway_secret,
            max_skew_sec=resolved.gateway_max_skew_sec,
        )
        html = render_share_page(token, safe_direct_base_for_page(direct_base))
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    return app
