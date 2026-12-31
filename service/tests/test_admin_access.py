"""管理员邮箱白名单：网关模式下仅白名单邮箱可写，其余已登录账号只读。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import sign_headers

_BTIH = "a" * 40
_MAGNET = f"magnet:?xt=urn:btih:{_BTIH}&dn=Demo"
_ADMIN = "adep@foxmail.com"
_GUEST = "guest@example.test"


def _headers(method: str, path: str, email: str) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers["X-Adep-Email"] = email
    return headers


def test_non_admin_can_read_but_write_is_forbidden(client: TestClient) -> None:
    # 只读：任务/设置等受保护 GET 仍可访问
    reads = ["/api/tasks", "/api/settings", "/api/shares"]
    for path in reads:
        ok = client.get(path, headers=_headers("GET", path, _GUEST))
        assert ok.status_code == 200, f"{path}: {ok.text}"

    # 写操作：非管理员一律 403，不触达业务逻辑
    writes = [
        ("POST", "/api/tasks", {"magnet": _MAGNET}),
        ("PUT", "/api/settings", {"download_limit": 0}),
        ("DELETE", "/api/tasks/1", {}),
        ("POST", "/api/catalog/collections/refresh", {}),
    ]
    for method, path, body in writes:
        response = client.request(method, path, json=body, headers=_headers(method, path, _GUEST))
        assert response.status_code == 403, f"{method} {path}: {response.text}"
        assert response.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"


def test_admin_can_write_and_me_reports_permissions(client: TestClient) -> None:
    # 默认签名即管理员邮箱：创建任务成功
    created = client.post(
        "/api/tasks", json={"magnet": _MAGNET}, headers=sign_headers(method="POST", path="/api/tasks")
    )
    assert created.status_code in (200, 201), created.text

    me_admin = client.get("/api/me", headers=sign_headers(path="/api/me"))
    assert me_admin.status_code == 200
    assert me_admin.json()["permissions"] == {
        "can_write": True,
        "role": "admin",
        "all_devices": True,
        "devices": {},
    }

    me_guest = client.get("/api/me", headers=_headers("GET", "/api/me", _GUEST))
    assert me_guest.status_code == 200
    assert me_guest.json()["permissions"] == {
        "can_write": False,
        "role": "readonly",
        "all_devices": False,
        "acl_configured": False,
        "devices": {},
    }


def test_admin_email_is_case_and_whitespace_insensitive(client: TestClient) -> None:
    mixed = "  ADEP@Foxmail.COM  "
    headers = sign_headers(method="POST", path="/api/tasks")
    headers["X-Adep-Email"] = mixed
    created = client.post("/api/tasks", json={"magnet": _MAGNET}, headers=headers)
    assert created.status_code in (200, 201), created.text


def test_readonly_identity_blocked_on_all_write_endpoints(client: TestClient) -> None:
    """中间件兜底应覆盖其余写接口类别：只读身份一律 403，不触达业务逻辑。"""
    writes: list[tuple[str, str, dict[str, object]]] = [
        ("DELETE", "/api/shares/1", {}),
        ("POST", "/api/catalog/sources", {}),
        ("PUT", "/api/catalog/sources/1", {}),
        ("DELETE", "/api/catalog/sources/1", {}),
        ("POST", "/api/library/games", {}),
        ("PUT", "/api/library/games/1", {}),
        ("DELETE", "/api/library/games/1", {}),
        ("PUT", "/api/publish/settings", {}),
        ("POST", "/api/publish/access-token/rotate", {}),
        ("POST", "/api/system/alerts/check", {}),
        ("POST", "/api/tasks/1/pause", {}),
        ("POST", "/api/tasks/1/share", {}),
    ]
    for method, path, body in writes:
        response = client.request(method, path, json=body, headers=_headers(method, path, _GUEST))
        assert response.status_code == 403, f"{method} {path}: {response.text}"
        assert response.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY", f"{method} {path}"
