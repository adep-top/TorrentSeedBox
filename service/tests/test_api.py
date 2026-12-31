from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app import __version__
from app.config import Settings
from app.main import create_app, origin_form_target
from tests.conftest import TEST_SECRET, direct_headers, sign_headers


def test_healthz_public_and_db_initialized(client: TestClient, settings: Settings) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "torrentseedbox"
    assert body["version"] == __version__
    assert set(body["build"].keys()) == {"ref", "commit", "time"}
    assert settings.db_path.is_file()


def test_api_me_requires_valid_gateway_signature(client: TestClient) -> None:
    unauthorized = client.get("/api/me")
    assert unauthorized.status_code == 401
    body = unauthorized.json()
    assert body["error"]["code"] == "TSB_AUTH_MISSING"
    assert "message" in body["error"]

    headers = sign_headers(path="/api/me")
    ok = client.get("/api/me", headers=headers)
    assert ok.status_code == 200
    assert ok.json() == {
        "authenticated": True,
        "auth_mode": "gateway",
        "user_id": "user-1",
        "email": "adep@foxmail.com",
        "service": "proj/torrentseedbox",
        "hub_url": "https://adep.top",
        "permissions": {
            "can_write": True,
            "role": "admin",
            "all_devices": True,
            "devices": {},
        },
    }

    bad = client.get("/api/me", headers={**headers, "X-Adep-Signature": "deadbeef"})
    assert bad.status_code == 401
    assert bad.json()["error"]["code"] == "TSB_AUTH_BAD_SIGNATURE"


def test_signature_binds_query_and_method(client: TestClient) -> None:
    headers = sign_headers(path="/api/me?x=1")
    assert client.get("/api/me?x=1", headers=headers).status_code == 200
    # 同一签名用于无 query 路径必须失败
    assert client.get("/api/me", headers=headers).status_code == 401
    # 方法也参与签名
    headers_post = sign_headers(method="POST", path="/api/me")
    assert client.get("/api/me", headers=headers_post).status_code == 401


def test_unknown_api_path_is_401_before_404_and_authed_404_is_envelope(client: TestClient) -> None:
    no_auth = client.get("/api/does-not-exist")
    assert no_auth.status_code == 401
    authed = client.get("/api/does-not-exist", headers=sign_headers(path="/api/does-not-exist"))
    assert authed.status_code == 404
    assert authed.json()["error"]["code"] == "TSB_NOT_FOUND"

    public = client.get("/does-not-exist")
    assert public.status_code == 404
    assert public.json()["error"]["code"] == "TSB_NOT_FOUND"


def test_landing_page_standalone_html(landing_fallback_client: TestClient) -> None:
    response = landing_fallback_client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert "TorrentSeedBox" in response.text
    assert "/assets/" not in response.text


def _create_share(client: TestClient, magnet: str | None = None, title: str = "Demo") -> dict:
    magnet = magnet or ("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Demo")
    created = client.post(
        "/api/tasks",
        json={"magnet": magnet, "title": title},
        headers=sign_headers(method="POST", path="/api/tasks"),
    )
    assert created.status_code in (200, 201)
    task_id = created.json()["task"]["id"]
    share_path = f"/api/tasks/{task_id}/share"
    shared = client.post(
        share_path, json={}, headers=sign_headers(method="POST", path=share_path)
    )
    assert shared.status_code == 200
    return shared.json()


def test_share_page_relative_without_valid_direct_base(client: TestClient) -> None:
    share = _create_share(client)
    token = share["token"]
    response = client.get(f"/s/{token}")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert 'data-mode="relative"' in response.text
    assert f'href="/s/{token}"' in response.text
    assert "/assets/" not in response.text

    # 伪造/过期直连基地址头必须被忽略，保持相对链接
    forged = client.get(
        f"/s/{token}",
        headers={
            "X-Adep-Direct-Base": "http://[2001:db8::9]:18080",
            "X-Adep-Direct-Ts": "1",
            "X-Adep-Direct-Signature": "bad",
        },
    )
    assert forged.status_code == 200
    assert 'data-mode="relative"' in forged.text
    assert "2001:db8::9" not in forged.text


def test_share_page_ignores_injected_direct_base_keeps_relative_links(client: TestClient) -> None:
    """域名（Hub）访问时页面链接保持相对路径，跟随当前访问地址走 IPv4，不被改写成 IPv6 字面量。"""
    share = _create_share(client)
    token = share["token"]
    base = "http://[2001:db8:6ce9:8200::1]:18080"
    response = client.get(
        f"/s/{token}", headers={**direct_headers(base), "Host": "box.adep.top"}
    )
    assert response.status_code == 200
    assert 'data-mode="relative"' in response.text
    assert f'href="/s/{token}"' in response.text
    assert base not in response.text
    assert "2001:db8" not in response.text


def test_share_page_direct_ipv6_host_uses_relative_ipv6_link(client: TestClient) -> None:
    """IPv6 直连地址访问时页面链接相对路径，浏览器按 IPv6 字面量源站解析。"""
    share = _create_share(client)
    token = share["token"]
    response = client.get(
        f"/s/{token}", headers={"Host": "[2001:db8:6c4e:2d00::234]:18080"}
    )
    assert response.status_code == 200
    assert 'data-mode="relative"' in response.text
    assert f'href="/s/{token}"' in response.text
    assert "http://" not in response.text


def test_share_page_invalid_token_returns_404_envelope(client: TestClient) -> None:
    response = client.get("/s/bad.token")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "TSB_SHARE_NOT_FOUND"


def test_origin_form_target_preserves_raw_path_and_query() -> None:
    assert (
        origin_form_target({"raw_path": b"/api/me", "query_string": b"a=1&b=%20"})
        == "/api/me?a=1&b=%20"
    )
    assert origin_form_target({"path": "/healthz", "query_string": b""}) == "/healthz"


def test_lifespan_initializes_database_for_fresh_app(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path / "fresh", gateway_secret=TEST_SECRET)
    with TestClient(create_app(settings)) as fresh:
        assert fresh.get("/healthz").status_code == 200
        assert settings.db_path.is_file()
