"""网关模式退出登录 / 切换账号：服务端代理 Hub 登出 + 只读账号自助退出放行。"""

from __future__ import annotations

import io
import json
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.auth import (
    HubSignoutError,
    HubSignoutResult,
    hub_session_cookie_header,
    keep_hub_set_cookies,
    request_hub_signout,
)
from app.config import ConfigError, Settings, load_settings
from app.engine import FakeTorrentEngine
from app.main import create_app
from tests.conftest import TEST_SECRET, sign_headers

LOGOUT_PATH = "/api/auth/logout"


def _logout_headers(
    *,
    secret: str = TEST_SECRET,
    method: str = "POST",
    path: str = LOGOUT_PATH,
    user_id: str = "user-1",
    email: str = "adep@foxmail.com",
    service: str = "proj/torrentseedbox",
    ts: int | None = None,
    signature: str | None = None,
) -> dict[str, str]:
    return sign_headers(
        secret=secret,
        method=method,
        path=path,
        user_id=user_id,
        email=email,
        service=service,
        ts=ts,
        signature=signature,
    )


def test_gateway_logout_signs_out_hub_relays_cookies_and_returns_login_url(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str]] = []

    def fake_signout(hub_base: str, cookie_header: str) -> HubSignoutResult:
        calls.append((hub_base, cookie_header))
        return HubSignoutResult(
            set_cookies=("__Secure-adep-auth.session_token=; Max-Age=0; Domain=.adep.top; Path=/",),
        )

    monkeypatch.setattr(main_module, "request_hub_signout", fake_signout)
    response = client.post(
        LOGOUT_PATH,
        headers={
            **_logout_headers(),
            "Cookie": "__Secure-adep-auth.session_token=tok; theme=dark; adep-auth.session_data=abc",
        },
        json={"redirect": "/tasks?tab=all"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "authenticated": False,
        "auth_mode": "gateway",
        "hub_url": "https://adep.top",
        "login_url": "https://adep.top/login?callbackURL="
        + quote("https://box.adep.top/tasks?tab=all", safe=""),
        "redirect_url": "https://adep.top/login?callbackURL="
        + quote("https://box.adep.top/tasks?tab=all", safe=""),
    }
    # 只把 Hub 会话 Cookie 转发给 Hub，其他 Cookie 不外带
    assert calls == [
        (
            "https://adep.top",
            "__Secure-adep-auth.session_token=tok; adep-auth.session_data=abc",
        )
    ]
    set_cookies = response.headers.get_list("set-cookie")
    assert set_cookies == [
        "__Secure-adep-auth.session_token=; Max-Age=0; Domain=.adep.top; Path=/"
    ]


def test_gateway_logout_uses_provider_logout_url_when_hub_returns_one(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider_url = "https://id.example.test/oidc/session/end?post_logout_redirect_uri=x"
    monkeypatch.setattr(
        main_module,
        "request_hub_signout",
        lambda hub, cookie: HubSignoutResult(provider_logout_url=provider_url),
    )
    response = client.post(
        LOGOUT_PATH,
        headers={**_logout_headers(), "Cookie": "__Secure-adep-auth.session_token=tok"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["redirect_url"] == provider_url
    assert body["login_url"].startswith("https://adep.top/login?callbackURL=")


@pytest.mark.parametrize(
    "redirect",
    [None, "https://evil.example/x", "//evil.example", "/\\evil", "/login", "/login?x=1", 123],
)
def test_gateway_logout_rejects_unsafe_redirect_targets(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, redirect: object
) -> None:
    monkeypatch.setattr(
        main_module,
        "request_hub_signout",
        lambda hub, cookie: HubSignoutResult(),
    )
    payload: dict[str, object] = {} if redirect is None else {"redirect": redirect}
    response = client.post(
        LOGOUT_PATH,
        headers={**_logout_headers(), "Cookie": "__Secure-adep-auth.session_token=tok"},
        json=payload,
    )
    assert response.status_code == 200
    assert response.json()["login_url"] == "https://adep.top/login?callbackURL=" + quote(
        "https://box.adep.top/games", safe=""
    )


def test_gateway_logout_without_hub_cookie_skips_hub_call(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_if_called(hub: str, cookie: str) -> HubSignoutResult:
        raise AssertionError("没有 Hub 会话 Cookie 时不应调用 Hub 登出")

    monkeypatch.setattr(main_module, "request_hub_signout", fail_if_called)
    response = client.post(LOGOUT_PATH, headers=_logout_headers())
    assert response.status_code == 200
    assert response.json()["redirect_url"].startswith("https://adep.top/login?callbackURL=")


def test_gateway_logout_hub_failure_returns_502(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(hub: str, cookie: str) -> HubSignoutResult:
        raise HubSignoutError("connect timeout")

    monkeypatch.setattr(main_module, "request_hub_signout", boom)
    response = client.post(
        LOGOUT_PATH,
        headers={**_logout_headers(), "Cookie": "__Secure-adep-auth.session_token=tok"},
    )
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "TSB_AUTH_HUB_UNAVAILABLE"


def test_gateway_logout_requires_identity_and_allows_readonly_account(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.post(LOGOUT_PATH).status_code == 401

    monkeypatch.setattr(
        main_module,
        "request_hub_signout",
        lambda hub, cookie: HubSignoutResult(),
    )
    readonly = client.post(
        LOGOUT_PATH,
        headers={
            **_logout_headers(email="viewer@example.com", user_id="viewer-1"),
            "Cookie": "__Secure-adep-auth.session_token=tok",
        },
    )
    assert readonly.status_code == 200, readonly.text
    assert readonly.json()["authenticated"] is False

    # 只读账号的其他写操作仍被 403 拦截
    blocked = client.post(
        "/api/auth/login",
        headers=sign_headers(method="POST", path="/api/auth/login", email="viewer@example.com"),
    )
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"


def test_gateway_logout_without_hub_url_returns_503(
    tmp_path: Path, engine: FakeTorrentEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(
        data_root=tmp_path / "data",
        gateway_secret=TEST_SECRET,
        gateway_max_skew_sec=60,
        public_base_url="https://seedbox.example.test",
    )
    with TestClient(create_app(settings, engine=engine)) as test_client:
        response = test_client.post(
            LOGOUT_PATH,
            headers={**_logout_headers(), "Cookie": "__Secure-adep-auth.session_token=tok"},
        )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "TSB_AUTH_HUB_NOT_CONFIGURED"


def test_hub_cookie_filters_only_hub_session_cookies() -> None:
    header = "tsb_session=keep-local; __Secure-adep-auth.session_token=a; better-auth.session_token=b; x=y"
    assert hub_session_cookie_header(header) == (
        "__Secure-adep-auth.session_token=a; better-auth.session_token=b"
    )
    assert hub_session_cookie_header(None) == ""
    assert hub_session_cookie_header("foo=bar") == ""

    cookies = keep_hub_set_cookies(
        [
            "__Secure-adep-auth.session_token=; Max-Age=0",
            "other=1",
            "adep-auth.session_data=; Max-Age=0",
        ]
    )
    assert cookies == (
        "__Secure-adep-auth.session_token=; Max-Age=0",
        "adep-auth.session_data=; Max-Age=0",
    )


class _FakeResponse:
    def __init__(self, status: int, body: dict[str, object], set_cookies: list[str]) -> None:
        self.status = status
        self._body = json.dumps(body).encode("utf-8")
        headers = Message()
        for cookie in set_cookies:
            headers.add_header("Set-Cookie", cookie)
        self.headers = headers

    def read(self, _limit: int = -1) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def test_request_hub_signout_posts_expected_request(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_urlopen(request, timeout: float = 0.0):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return _FakeResponse(
            200,
            {"success": True, "url": "https://id.example.test/end"},
            [
                "__Secure-adep-auth.session_token=; Max-Age=0; Domain=.adep.top; Path=/",
                "unrelated=1; Path=/",
            ],
        )

    monkeypatch.setattr("app.auth.urllib.request.urlopen", fake_urlopen)
    result = request_hub_signout(
        "https://adep.top/", "__Secure-adep-auth.session_token=tok", timeout_sec=3.0
    )
    assert captured["url"] == "https://adep.top/api/auth/sign-out"
    assert captured["method"] == "POST"
    headers = captured["headers"]
    assert isinstance(headers, dict)
    assert headers["origin"] == "https://adep.top"
    assert headers["cookie"] == "__Secure-adep-auth.session_token=tok"
    assert captured["body"] == {"callbackURL": "/login", "disableRedirect": True}
    assert captured["timeout"] == 3.0
    assert result.provider_logout_url == "https://id.example.test/end"
    assert result.set_cookies == (
        "__Secure-adep-auth.session_token=; Max-Age=0; Domain=.adep.top; Path=/",
    )


def test_request_hub_signout_maps_transport_and_http_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_url_error(request, timeout: float = 0.0):
        raise URLError("connection refused")

    monkeypatch.setattr("app.auth.urllib.request.urlopen", raise_url_error)
    with pytest.raises(HubSignoutError):
        request_hub_signout("https://adep.top", "c=v")

    def raise_http_error(request, timeout: float = 0.0):
        raise HTTPError("https://adep.top/api/auth/sign-out", 500, "boom", Message(), io.BytesIO(b""))

    monkeypatch.setattr("app.auth.urllib.request.urlopen", raise_http_error)
    with pytest.raises(HubSignoutError):
        request_hub_signout("https://adep.top", "c=v")

    # 空 Hub 地址 / 空 Cookie 不发起网络请求
    with pytest.raises(HubSignoutError):
        request_hub_signout("", "c=v")
    assert request_hub_signout("https://adep.top", "") == HubSignoutResult()


def test_hub_url_derivation_override_and_validation(tmp_path: Path) -> None:
    base_env = {"ADEP_GATEWAY_SECRET": "secret-1234567890"}
    derived = load_settings(base_env, data_root=tmp_path)
    assert derived.auth_hub_url == ""
    assert derived.auth_hub_base_url == "https://adep.top"

    override = load_settings(
        {**base_env, "TSB_AUTH_HUB_URL": "https://hub.example.test/"},
        data_root=tmp_path,
    )
    assert override.auth_hub_url == "https://hub.example.test"
    assert override.auth_hub_base_url == "https://hub.example.test"

    custom = load_settings(
        {**base_env, "TSB_PUBLIC_BASE_URL": "https://seed.example.test"},
        data_root=tmp_path,
    )
    assert custom.auth_hub_base_url == ""

    with pytest.raises(ConfigError, match="hub_url"):
        load_settings({**base_env, "TSB_AUTH_HUB_URL": "ftp://hub.example.test"}, data_root=tmp_path)
