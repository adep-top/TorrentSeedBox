"""独立部署（standalone）鉴权：管理员密码登录、会话 Cookie、公开只读与 WebSocket 鉴权。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.auth import SESSION_COOKIE_NAME, create_session_token, verify_session_token
from app.config import Settings
from app.engine import FakeTorrentEngine
from app.main import create_app
from app.passwords import hash_password

PASSWORD = "test-admin-password"
SESSION_SECRET = "test-session-secret-0123456789"


@pytest.fixture()
def standalone_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_root=tmp_path / "data",
        gateway_secret="",
        gateway_max_skew_sec=60,
        public_base_url="https://seedbox.example.test",
        auth_mode="standalone",
        admin_password_hash=hash_password(PASSWORD),
        session_secret=SESSION_SECRET,
        session_ttl_sec=3600,
    )


@pytest.fixture()
def standalone_client(
    standalone_settings: Settings, engine: FakeTorrentEngine
) -> Iterator[TestClient]:
    with TestClient(create_app(standalone_settings, engine=engine)) as test_client:
        yield test_client


def _login(client: TestClient, password: str = PASSWORD):
    return client.post("/api/auth/login", json={"password": password})


def test_session_token_roundtrip_tamper_expiry_and_secret() -> None:
    now = 1_800_000_000
    token = create_session_token(SESSION_SECRET, subject="admin", ttl_sec=60, now=now)
    assert verify_session_token(token, SESSION_SECRET, now=now + 59) == "admin"
    assert verify_session_token(token, SESSION_SECRET, now=now + 60) is None
    assert verify_session_token(token, "other-secret", now=now) is None
    assert verify_session_token(token + "x", SESSION_SECRET, now=now) is None
    assert verify_session_token("", SESSION_SECRET, now=now) is None
    body, _, signature = token.partition(".")
    assert verify_session_token(f"{body}.00", SESSION_SECRET, now=now) is None


def test_anonymous_me_and_protected_endpoints(standalone_client: TestClient) -> None:
    me = standalone_client.get("/api/me")
    assert me.status_code == 200
    assert me.json() == {"authenticated": False, "auth_mode": "standalone"}

    for path in ("/api/tasks", "/api/shares", "/api/settings", "/api/publish", "/api/system/stats"):
        response = standalone_client.get(path)
        assert response.status_code == 401, path
        assert response.json()["error"]["code"] == "TSB_AUTH_MISSING"

    write = standalone_client.post("/api/tasks", json={"magnet": "magnet:?xt=urn:btih:" + "a" * 40})
    assert write.status_code == 401

    # 匿名访客仍可只读浏览公开目录接口（与网关模式一致）
    games = standalone_client.get("/api/catalog/games")
    assert games.status_code == 200
    collections = standalone_client.get("/api/catalog/collections")
    assert collections.status_code == 200


def test_login_me_access_and_logout(standalone_client: TestClient) -> None:
    wrong = _login(standalone_client, "wrong-password")
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "TSB_AUTH_INVALID_CREDENTIALS"
    assert not standalone_client.cookies.get(SESSION_COOKIE_NAME)

    ok = _login(standalone_client)
    assert ok.status_code == 200
    assert ok.json()["authenticated"] is True
    assert ok.json()["user_id"] == "admin"
    cookie_header = ok.headers.get("set-cookie", "")
    assert SESSION_COOKIE_NAME in cookie_header
    assert "HttpOnly" in cookie_header

    me = standalone_client.get("/api/me")
    assert me.status_code == 200
    body = me.json()
    assert body["authenticated"] is True
    assert body["auth_mode"] == "standalone"
    assert body["user_id"] == "admin"
    assert body["name"] == "管理员"

    tasks = standalone_client.get("/api/tasks")
    assert tasks.status_code == 200
    assert tasks.json()["items"] == []

    created = standalone_client.post(
        "/api/tasks",
        json={"magnet": "magnet:?xt=urn:btih:" + "b" * 40, "title": "standalone demo"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["task"]["title"] == "standalone demo"

    settings = standalone_client.put("/api/settings", json={"bt.max_active_downloads": 2})
    assert settings.status_code == 200
    assert settings.json()["settings"]["bt.max_active_downloads"] == 2

    logout = standalone_client.post("/api/auth/logout")
    assert logout.status_code == 200
    assert logout.json() == {"authenticated": False}
    assert standalone_client.get("/api/tasks").status_code == 401
    assert standalone_client.get("/api/me").json()["authenticated"] is False


def test_tampered_cookie_is_rejected(standalone_client: TestClient) -> None:
    standalone_client.cookies.set(SESSION_COOKIE_NAME, "forged.signature")
    assert standalone_client.get("/api/tasks").status_code == 401
    me = standalone_client.get("/api/me")
    assert me.status_code == 200
    assert me.json()["authenticated"] is False


def test_login_rate_limited_after_repeated_failures(standalone_client: TestClient) -> None:
    for _ in range(10):
        assert _login(standalone_client, "wrong").status_code == 401
    blocked = _login(standalone_client, PASSWORD)
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "TSB_AUTH_RATE_LIMITED"


def test_websocket_requires_standalone_session(standalone_client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), standalone_client.websocket_connect("/api/ws"):
        pass

    assert _login(standalone_client).status_code == 200
    with standalone_client.websocket_connect("/api/ws") as websocket:
        snapshot = websocket.receive_json()
        assert snapshot["type"] == "snapshot"
        assert "tasks" in snapshot


def test_gateway_mode_keeps_signature_auth_and_disables_password_login(client: TestClient) -> None:
    # 默认 conftest 的 client 是 gateway 模式：密码登录接口不可匿名调用
    response = client.post("/api/auth/login", json={"password": PASSWORD})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TSB_AUTH_MISSING"
    # gateway 模式 /api/me 仍要求网关签名
    assert client.get("/api/me").status_code == 401
