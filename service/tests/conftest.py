from __future__ import annotations

import dataclasses
import shutil
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import direct_base_signature, gateway_signature
from app.config import Settings
from app.engine import FakeTorrentEngine
from app.main import create_app

TEST_SECRET = "test-gateway-secret-0123456789"


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_root=tmp_path / "data",
        gateway_secret=TEST_SECRET,
        gateway_max_skew_sec=60,
        public_base_url="https://box.adep.top",
        # 既有媒体同步用例沿用单一候选根（emuMMC 路径）；新探测/回落用例在例内覆盖双候选。
        album_roots=("/emuMMC/SD00/Nintendo/Album",),
    )


@pytest.fixture()
def engine(settings: Settings) -> FakeTorrentEngine:
    return FakeTorrentEngine(settings)


@pytest.fixture(autouse=True)
def fake_disk_space(monkeypatch: pytest.MonkeyPatch) -> None:
    """单测不依赖开发机真实剩余磁盘（默认低空间阈值 50 GB）；低空间场景在用例内显式覆写。"""
    monkeypatch.setattr(
        "app.tasks.shutil.disk_usage",
        lambda _path: shutil._ntuple_diskusage(
            total=10 * 1024**4, used=9 * 1024**4, free=1024**4
        ),
    )


@pytest.fixture()
def client(settings: Settings, engine: FakeTorrentEngine) -> Iterator[TestClient]:
    with TestClient(create_app(settings, engine=engine)) as test_client:
        yield test_client


def app_for(client: TestClient) -> FastAPI:
    """从 TestClient 取回其背后的 FastAPI 应用实例。

    Starlette 的 TestClient 按 ASGI 可调用协议保存 ``app``，静态类型不承诺 ``state``；
    ``create_app`` 实际返回 FastAPI，用 isinstance 核对同一实例后收窄，供消费点读 ``app.state``。
    """
    app = client.app
    if not isinstance(app, FastAPI):
        raise TypeError(f"TestClient.app 不是 FastAPI 实例: {type(app).__name__}")
    return app


@pytest.fixture()
def landing_fallback_client(
    settings: Settings, tmp_path: Path
) -> Iterator[TestClient]:
    """无构建入口的首页回退用客户端：static_dir 指向空临时目录，强制 M1 standalone 页。"""
    empty_static = tmp_path / "empty-static"
    empty_static.mkdir()
    fallback_settings = dataclasses.replace(settings, static_dir=empty_static)
    engine = FakeTorrentEngine(fallback_settings)
    with TestClient(create_app(fallback_settings, engine=engine)) as test_client:
        yield test_client


def sign_headers(
    *,
    secret: str = TEST_SECRET,
    method: str = "GET",
    path: str = "/api/me",
    user_id: str = "user-1",
    email: str = "adep@foxmail.com",
    service: str = "proj/torrentseedbox",
    ts: int | None = None,
    signature: str | None = None,
) -> dict[str, str]:
    timestamp = str(int(time.time()) if ts is None else ts)
    digest = signature or gateway_signature(secret, method, path, user_id, timestamp)
    return {
        "X-Adep-User-Id": user_id,
        "X-Adep-Email": email,
        "X-Adep-Service": service,
        "X-Adep-Ts": timestamp,
        "X-Adep-Signature": digest,
    }


def direct_headers(
    base: str,
    *,
    secret: str = TEST_SECRET,
    ts: int | None = None,
    signature: str | None = None,
) -> dict[str, str]:
    timestamp = str(int(time.time()) if ts is None else ts)
    digest = signature or direct_base_signature(secret, base, timestamp)
    return {
        "X-Adep-Direct-Base": base,
        "X-Adep-Direct-Ts": timestamp,
        "X-Adep-Direct-Signature": digest,
    }


def header_pairs(headers: Mapping[str, str]) -> list[tuple[bytes, bytes]]:
    return [(key.lower().encode("latin-1"), value.encode("latin-1")) for key, value in headers.items()]


def delete_confirmed(client: TestClient, path: str, headers: Mapping[str, str] | None = None) -> Any:
    """DELETE 带二次确认 body；TestClient.delete 不接受 body，走 request()。"""
    return client.request("DELETE", path, json={"confirmed": True}, headers=dict(headers or {}))
