"""`/api/wechat-funnel` 服务号引流代理端点（Hub follow-gate status 透传 + 回落）。"""
from __future__ import annotations

import json
import urllib.error

from fastapi.testclient import TestClient

from app.config import Settings
from app.engine import FakeTorrentEngine
from app.main import create_app


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self, _n: int) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _client(settings: Settings) -> TestClient:
    engine = FakeTorrentEngine(settings)
    return TestClient(create_app(settings, engine=engine))


def _settings(tmp_path) -> Settings:
    return Settings(
        data_root=tmp_path / "data",
        gateway_secret="test-gateway-secret-0123456789",
        gateway_max_skew_sec=60,
        public_base_url="https://box.adep.top",
    )


def test_funnel_hub_ok(monkeypatch, tmp_path) -> None:
    """Hub 可达：透传 serviceName / qrImageUrl / hint，keyword 固定 tsb。"""
    payload = json.dumps(
        {
            "success": True,
            "status": {
                "enabled": True,
                "serviceName": "云驿柯站服务号",
                "qr": {"kind": "shared", "imageUrl": "https://qr.example/x.png", "scene": "s1"},
                "hint": "关注后发送 tsb",
            },
        }
    ).encode("utf-8")
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *a, **k: _FakeResponse(payload)
    )
    with _client(_settings(tmp_path)) as client:
        data = client.get("/api/wechat-funnel").json()
    assert data == {
        "ok": True,
        "keyword": "tsb",
        "serviceName": "云驿柯站服务号",
        "qrImageUrl": "https://qr.example/x.png",
        "hint": "关注后发送 tsb",
    }


def test_funnel_hub_unreachable_falls_back(monkeypatch, tmp_path) -> None:
    """Hub 不可达：ok=false + 默认关键字，前端回落占位二维码。"""
    def _boom(*_a, **_k):
        raise urllib.error.URLError("down")

    monkeypatch.setattr("urllib.request.urlopen", _boom)
    with _client(_settings(tmp_path)) as client:
        data = client.get("/api/wechat-funnel").json()
    assert data == {"ok": False, "keyword": "tsb", "serviceName": None, "qrImageUrl": None}


def test_funnel_malformed_payload_falls_back(monkeypatch, tmp_path) -> None:
    """Hub 返回非预期形状（status 缺失）：同样回落，不 500。"""
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *a, **k: _FakeResponse(b'{"success":true}')
    )
    with _client(_settings(tmp_path)) as client:
        data = client.get("/api/wechat-funnel").json()
    assert data["ok"] is False
    assert data["keyword"] == "tsb"