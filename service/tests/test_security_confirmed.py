"""D50：平台记录删除/危险操作服务端二次确认门禁（docs/17 §E5）。

服务端强制 `confirmed=true`，不信任前端；缺门禁一律 400 `TSB_CONFIRM_REQUIRED`，
放行后由服务层返回记录不存在/业务错误。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import sign_headers

# 平台记录删除/危险收口接口（设备侧危险动作门禁见 test_devices / test_security_tokens）。
_RECORD_DELETE_PATHS = [
    "/api/tasks/9999",
    "/api/shares/9999",
    "/api/catalog/sources/9999",
    "/api/library/games/123",
    "/api/library/games/123/images?url=x",
    "/api/library/uploads/up-1",
]


def test_record_deletes_require_confirmed(client: TestClient) -> None:
    for path in _RECORD_DELETE_PATHS:
        resp = client.request(
            "DELETE", path, headers=sign_headers(method="DELETE", path=path)
        )
        assert resp.status_code == 400, (path, resp.status_code, resp.text)
        assert resp.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED", path


def test_record_delete_confirmed_passes_gate_and_returns_service_404(client: TestClient) -> None:
    resp = client.request(
        "DELETE",
        "/api/shares/9999",
        json={"confirmed": True},
        headers=sign_headers(method="DELETE", path="/api/shares/9999"),
    )
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "TSB_SHARE_NOT_FOUND"
