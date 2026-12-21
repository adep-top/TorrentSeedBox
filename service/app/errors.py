"""统一 API 错误类型与信封（`{"error":{"code","message"}}`，见 docs/05-api-design.md）。"""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    """业务/鉴权错误；由 FastAPI 异常处理器转成统一错误信封。"""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        headers: dict[str, str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}
        self.extra = extra or {}

    def payload(self) -> dict[str, Any]:
        body: dict[str, Any] = {"error": {"code": self.code, "message": self.message}}
        body.update(self.extra)
        return body
