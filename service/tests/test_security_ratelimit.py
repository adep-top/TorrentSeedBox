"""E5 高风险接口限流：429 触发/恢复/读接口不受影响（docs/17 §E5）。"""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app import ratelimit
from app.errors import ApiError
from tests.conftest import sign_headers

_ADMIN = "adep@foxmail.com"


@pytest.fixture(autouse=True)
def _reset_limiter() -> Iterator[None]:
    ratelimit.reset()
    yield
    ratelimit.reset()


def test_enforce_allows_up_to_limit_then_429() -> None:
    max_events, _window = ratelimit.LIMITS["device.danger"]
    for _ in range(max_events):
        ratelimit.enforce("device.danger", "actor-1", "dev-1")
    with pytest.raises(ApiError) as exc:
        ratelimit.enforce("device.danger", "actor-1", "dev-1")
    assert exc.value.status == 429
    assert exc.value.code == "TSB_RATE_LIMITED"


def test_limit_isolated_by_actor_and_device() -> None:
    ratelimit.enforce("device.danger", "actor-a", "dev-1")
    # 不同 actor / 不同设备不受同一桶影响
    assert ratelimit.remaining("device.danger", "actor-b", "dev-1") == ratelimit.LIMITS["device.danger"][0]
    assert ratelimit.remaining("device.danger", "actor-a", "dev-2") == ratelimit.LIMITS["device.danger"][0]
    assert ratelimit.remaining("device.danger", "actor-a", "dev-1") == ratelimit.LIMITS["device.danger"][0] - 1


def test_window_recovers_after_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    ratelimit.enforce("auth.login", "1.2.3.4")
    base = time.time()
    monkeypatch.setattr(time, "time", lambda: base + 9999)
    assert ratelimit.remaining("auth.login", "1.2.3.4") == ratelimit.LIMITS["auth.login"][0]


def test_route_dispatch_rate_limited_but_reads_unaffected(client: TestClient) -> None:
    created = client.post(
        "/api/devices", json={"name": "限流设备"}, headers=sign_headers(method="POST", path="/api/devices")
    ).json()
    device_id = created["device"]["device_id"]
    path = f"/api/devices/{device_id}/dispatch"
    headers = sign_headers(method="POST", path=path)

    install_limit = ratelimit.LIMITS["device.install"][0]
    last_status = 201
    for _ in range(install_limit + 1):
        resp = client.post(
            path,
            json={"action": "install", "nsp_url": "https://box.adep.top/s/t/demo.nsp"},
            headers=headers,
        )
        last_status = resp.status_code
    assert last_status == 429
    assert resp.json()["error"]["code"] == "TSB_RATE_LIMITED"

    # 只读 GET 不经过限流，仍正常
    reads = [
        "/api/devices",
        "/api/devices/stats",
        "/api/devices/metrics",
        "/api/devices/alerts",
        f"/api/devices/{device_id}/tasks",
    ]
    for read_path in reads:
        ok = client.get(read_path, headers=sign_headers(method="GET", path=read_path))
        assert ok.status_code == 200, f"{read_path}: {ok.text}"


def test_unknown_action_is_unlimited() -> None:
    # 未登记动作键不设限：反复调用不抛 429，剩余次数口径为 0。
    for _ in range(50):
        ratelimit.enforce("device.not_registered_action", "actor-x", "dev-x")
    assert ratelimit.remaining("device.not_registered_action", "actor-x", "dev-x") == 0


def test_window_clears_on_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    # D48 口径：reset 清空当前模式的全部窗口（内存兜底清字典，共享 DB 清表），额度恢复。
    max_events, _ = ratelimit.LIMITS["auth.login"]
    for _ in range(max_events):
        ratelimit.enforce("auth.login", "restart-actor")
    assert ratelimit.remaining("auth.login", "restart-actor") == 0
    ratelimit.reset()
    assert ratelimit.remaining("auth.login", "restart-actor") == max_events


def test_unconfigured_falls_back_to_memory_store() -> None:
    # D48 兜底口径：未调用 configure 时限流状态只存在进程内存字典，无 DB 句柄。
    ratelimit.close()
    assert isinstance(ratelimit._store, ratelimit._MemoryStore)
    ratelimit.enforce("device.danger", "local-actor", "local-dev")
    assert "device.danger|local-actor|local-dev" in ratelimit._store.buckets
    ratelimit.reset()


def test_token_rotate_rate_limited(client: TestClient) -> None:
    created = client.post(
        "/api/devices", json={"name": "限流 Token 设备"}, headers=sign_headers(method="POST", path="/api/devices")
    ).json()
    device_id = created["device"]["device_id"]
    path = f"/api/devices/{device_id}/token/rotate"
    headers = sign_headers(method="POST", path=path)
    rotate_limit = ratelimit.LIMITS["device.token_rotate"][0]

    for _ in range(rotate_limit):
        resp = client.post(path, json={"confirmed": True}, headers=headers)
        assert resp.status_code == 200, resp.text
    blocked = client.post(path, json={"confirmed": True}, headers=headers)
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "TSB_RATE_LIMITED"
