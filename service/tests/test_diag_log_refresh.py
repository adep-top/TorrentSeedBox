"""G1 收口：诊断包日志后台刷新 + 脱敏缓存 + await_log 长预算（单测）。

覆盖：
- 进程内缓存成功/失败态、成功结果入库前脱敏（token/Bearer/URL 查询串/密钥不落缓存）；
- 服务级后台刷新：成功沉淀脱敏缓存、失败仅存原因；
- HTTP 接口：POST 202、GET 状态、缓存进入诊断包、在途 409、只读 403、审计落库；
- `build_pack` / `_syslog_section`：await_log 放宽到 60s 预算、默认路径不访问设备链路、缓存命中/失败降级。
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import diag_log_cache, main
from app.diagnostic_pack import LIMITS, _syslog_section
from tests.conftest import app_for, sign_headers

_ADMIN = "adep@foxmail.com"
_GUEST = "guest@example.test"


def _headers(method: str, path: str, email: str = _ADMIN) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers["X-Adep-Email"] = email
    return headers


def _seed(client: TestClient) -> tuple[str, str]:
    created = client.post(
        "/api/devices",
        json={"name": "日志刷新设备"},
        headers=sign_headers(method="POST", path="/api/devices"),
    ).json()
    device_id = created["device"]["device_id"]
    token = created["token"]
    client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle"},
        headers={"X-Device-Token": token},
    )
    return device_id, token


# —— 缓存模块 ——


def test_cache_success_stores_redacted_only() -> None:
    diag_log_cache.clear()
    secret = "tsbd_secretABC1234567890"
    result = {
        "available": True,
        "source": "device_real_time",
        "file_bytes": 900,
        "truncated": False,
        "tail_lines": [f"Authorization: Bearer {secret}", "normal boot line"],
        "tail_bytes": 80,
        "elapsed_ms": 420,
    }
    diag_log_cache.store_success("sw-cache-x", result)
    entry = diag_log_cache.get("sw-cache-x")
    assert entry is not None
    assert entry["status"] == "success"
    text = str(entry)
    assert secret not in text
    assert "tsbd_<redacted>" in text or "Bearer <redacted>" in text
    diag_log_cache.clear()


def test_cache_failure_keeps_only_reason() -> None:
    diag_log_cache.clear()
    diag_log_cache.store_failure("sw-cache-y", "timeout", "目录列举任务超时，未读取日志。")
    entry = diag_log_cache.status("sw-cache-y")
    assert entry["status"] == "failed"
    assert entry["result"]["reason"] == "timeout"
    assert "目录列举任务超时" in entry["result"]["message"]
    diag_log_cache.clear()


# —— 服务级后台刷新 ——


def test_service_refresh_success_stores_redacted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    device_id, _ = _seed(client)
    app = app_for(client)
    svc = app.state.devices
    diag_log_cache.clear()
    secret = "tsbd_refreshSecretABC1234567890"

    def _fake_fetch(_device_id: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "available": True,
            "source": "device_real_time",
            "file_bytes": 900,
            "truncated": False,
            "tail_lines": [f"password={secret}", "normal line"],
            "tail_bytes": 60,
            "elapsed_ms": 300,
        }

    monkeypatch.setattr(svc, "read_device_log_tail", _fake_fetch)
    out = svc.refresh_diag_log_cache(device_id)
    assert out["status"] == "success"
    entry = diag_log_cache.get(device_id)
    assert entry is not None
    assert secret not in str(entry)
    diag_log_cache.clear()


def test_service_refresh_failure_stores_reason(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    device_id, _ = _seed(client)
    app = app_for(client)
    svc = app.state.devices
    diag_log_cache.clear()

    def _fake_fetch(_device_id: str, **kwargs: Any) -> dict[str, Any]:
        return {"available": False, "reason": "offline", "message": "设备离线（心跳超时），未发起读取。"}

    monkeypatch.setattr(svc, "read_device_log_tail", _fake_fetch)
    out = svc.refresh_diag_log_cache(device_id)
    assert out["status"] == "failed"
    assert out["result"]["reason"] == "offline"
    diag_log_cache.clear()


# —— HTTP 接口 ——


def test_post_refresh_202_and_pack_carries_redacted_cache(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    device_id, _ = _seed(client)
    app = app_for(client)
    svc = app.state.devices
    diag_log_cache.clear()
    secret = "tsbd_httpSecretXYZ1234567890"

    def _fake_fetch(_device_id: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "available": True,
            "source": "device_real_time",
            "file_bytes": 765_852,
            "truncated": True,
            "tail_lines": [f"token={secret}", "last boot line"],
            "tail_bytes": 44,
            "elapsed_ms": 5_200,
        }

    monkeypatch.setattr(svc, "read_device_log_tail", _fake_fetch)
    # 单测内后台线程同步执行，避免线程时序抖动。
    monkeypatch.setattr(main, "_kick_diag_log_refresh", lambda _svc, dev: _svc.refresh_diag_log_cache(dev))

    post_path = f"/api/devices/{device_id}/diagnostic-pack/log-refresh"
    resp = client.post(post_path, headers=_headers("POST", post_path))
    assert resp.status_code == 202, resp.text

    status = client.get(post_path, headers=_headers("GET", post_path)).json()
    assert status["status"] == "success"
    assert status["result"] is not None
    assert secret not in str(status)

    pack_path = f"/api/devices/{device_id}/diagnostic-pack?format=json"
    pack = client.get(pack_path, headers=_headers("GET", pack_path)).json()
    syslog = pack["sections"]["sys25_log"]
    assert syslog["available"] is True
    assert syslog["cached"] is True
    assert syslog["fetched_at"] is not None
    assert secret not in pack_path  # noop
    assert secret not in str(pack["sections"]["sys25_log"])
    diag_log_cache.clear()


def test_refresh_returns_409_when_pending(client: TestClient) -> None:
    device_id, _ = _seed(client)
    diag_log_cache.clear()
    diag_log_cache.mark_pending(device_id)
    post_path = f"/api/devices/{device_id}/diagnostic-pack/log-refresh"
    resp = client.post(post_path, headers=_headers("POST", post_path))
    assert resp.status_code == 409
    diag_log_cache.clear()


def test_readonly_forbidden_on_refresh(client: TestClient) -> None:
    device_id, _ = _seed(client)
    post_path = f"/api/devices/{device_id}/diagnostic-pack/log-refresh"
    guest_post = client.post(post_path, headers=_headers("POST", post_path, _GUEST))
    assert guest_post.status_code == 403
    assert guest_post.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"
    guest_get = client.get(post_path, headers=_headers("GET", post_path, _GUEST))
    assert guest_get.status_code == 403


def test_refresh_audit_recorded(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    device_id, _ = _seed(client)
    app = app_for(client)
    svc = app.state.devices
    diag_log_cache.clear()
    monkeypatch.setattr(svc, "read_device_log_tail", lambda _device_id, **kw: {
        "available": False, "reason": "offline", "message": "离线"
    })
    monkeypatch.setattr(main, "_kick_diag_log_refresh", lambda _svc, dev: _svc.refresh_diag_log_cache(dev))
    post_path = f"/api/devices/{device_id}/diagnostic-pack/log-refresh"
    client.post(post_path, headers=_headers("POST", post_path))
    logs = client.get("/api/audit-logs", headers=_headers("GET", "/api/audit-logs")).json()
    actions = {row["action"] for row in logs["items"]}
    assert "device.diagnostic_log_refresh" in actions
    diag_log_cache.clear()


# —— build_pack / _syslog_section 预算与缓存回落 ——


def test_await_log_passes_long_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def _fetcher(**kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {"available": True, "source": "device_real_time", "tail_lines": ["ok"], "tail_bytes": 2}

    section = _syslog_section(None, "sw-x", fetcher=_fetcher, await_log=True)
    assert section["available"] is True
    assert seen["timeout_sec"] == LIMITS["log_fetch_await_timeout_sec"] == 90
    assert seen["ls_budget_sec"] == LIMITS["log_fetch_await_ls_budget_sec"] == 45


def test_default_path_skips_device_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def _fetcher(**kwargs: Any) -> dict[str, Any]:
        nonlocal called
        called = True
        return {"available": False, "reason": "timeout", "message": "不应在默认路径调用"}

    section = _syslog_section(None, "sw-x", fetcher=_fetcher, await_log=False)
    assert called is False  # 默认快速导出不阻塞在设备异步链路上
    assert section["available"] is False
    assert section["reason"] == "no_cached_log_dir"


def test_syslog_section_prefers_cached_result() -> None:
    log_cache = {
        "status": "success",
        "available": True,
        "fetched_at": 1_735_000_000,
        "stale": False,
        "result": {
            "available": True,
            "source": "device_real_time",
            "tail_lines": ["cached line"],
            "tail_bytes": 12,
            "file_bytes": 100,
            "truncated": False,
        },
    }
    section = _syslog_section(None, "sw-x", fetcher=None, log_cache=log_cache)
    assert section["available"] is True
    assert section["cached"] is True
    assert section["tail_lines"] == ["cached line"]


def _success_cache(stale: bool = False) -> dict[str, Any]:
    return {
        "status": "success",
        "available": True,
        "fetched_at": 1_735_000_000,
        "stale": stale,
        "result": {
            "available": True,
            "source": "device_real_time",
            "tail_lines": ["cached line"],
            "tail_bytes": 12,
            "file_bytes": 100,
            "truncated": False,
        },
    }


def test_fallback_to_cache_marks_stale_and_kicks_warmer() -> None:
    warmer_calls: list[str] = []

    def _warmer(dev: str) -> None:
        warmer_calls.append(dev)

    fetched = {"available": False, "reason": "timeout", "message": "目录列举任务超时，未读取日志。"}
    section = _syslog_section(
        None,
        "sw-x",
        fetcher=lambda **kw: fetched,
        await_log=True,
        log_cache=_success_cache(),
        log_warmer=_warmer,
    )
    assert section["available"] is True
    assert section["cached"] is True
    assert section["stale"] is True  # 实时失败回落缓存：不等 TTL 直接标 stale
    assert section["fallback_reason"] == "timeout"
    assert warmer_calls == ["sw-x"]  # 后台预热触发一次


def test_fast_export_cache_does_not_kick_warmer() -> None:
    warmer_calls: list[str] = []
    section = _syslog_section(
        None,
        "sw-x",
        fetcher=None,
        await_log=False,
        log_cache=_success_cache(stale=False),
        log_warmer=lambda dev: warmer_calls.append(dev),
    )
    assert section["available"] is True
    assert section["cached"] is True
    assert section["stale"] is False  # 非实时失败回落：stale 仍按 TTL 快照
    assert warmer_calls == []


def test_realtime_success_does_not_kick_warmer() -> None:
    warmer_calls: list[str] = []
    fetched = {"available": True, "source": "device_real_time", "tail_lines": ["fresh"], "tail_bytes": 5}
    section = _syslog_section(
        None,
        "sw-x",
        fetcher=lambda **kw: fetched,
        await_log=True,
        log_cache=_success_cache(),
        log_warmer=lambda dev: warmer_calls.append(dev),
    )
    assert section["available"] is True
    assert section["source"] == "device_real_time"
    assert "cached" not in section
    assert warmer_calls == []


def test_warmer_failure_does_not_break_section() -> None:
    def _warmer(_dev: str) -> None:
        raise RuntimeError("warm-up boom")

    fetched = {"available": False, "reason": "timeout", "message": "超时"}
    section = _syslog_section(
        None,
        "sw-x",
        fetcher=lambda **kw: fetched,
        await_log=True,
        log_cache=_success_cache(),
        log_warmer=_warmer,
    )
    assert section["available"] is True
    assert section["fallback_reason"] == "timeout"


def test_kick_refresh_dedup_pending(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    device_id, _ = _seed(client)
    app = app_for(client)
    svc = app.state.devices
    diag_log_cache.clear()
    started = threading.Event()
    release = threading.Event()

    def _fake_fetch(_device_id: str, **kwargs: Any) -> dict[str, Any]:
        started.set()
        release.wait(2)
        return {"available": False, "reason": "offline", "message": "离线"}

    monkeypatch.setattr(svc, "read_device_log_tail", _fake_fetch)
    main._kick_diag_log_refresh(svc, device_id)
    assert started.wait(2)
    main._kick_diag_log_refresh(svc, device_id)  # 在途 / pending 去重，不重复起线程
    assert len(main._diag_log_refresh_threads) == 1
    release.set()
    diag_log_cache.clear()


def test_syslog_section_degrades_on_failed_cache() -> None:
    log_cache = {
        "status": "failed",
        "available": False,
        "fetched_at": 1_735_000_000,
        "stale": False,
        "result": {"available": False, "reason": "timeout", "message": "后台刷新超时"},
    }
    section = _syslog_section(None, "sw-x", fetcher=None, log_cache=log_cache)
    assert section["available"] is False
    assert section["reason"] == "timeout"
