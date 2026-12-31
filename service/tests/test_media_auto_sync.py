"""J1 相册定时增量自动同步单测（docs/17 §J J1；docs/05 §J1）。

覆盖：
- 默认关闭门控；到期判定（未到间隔跳过）；在途 running 跳过不叠加；
- 离线跳过且不阻塞其余设备、不发告警；失败不阻塞、复用去重键；
- 设置校验（间隔边界 / subdir 穿越 / limit 边界）；开启二次确认门禁与审计落库；
- 只读身份写操作 403；状态只读接口；后台循环接线固化。
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import media_auto_sync as mas_mod
from app.config import Settings
from app.db import connect, initialize_database, read_setting, write_settings
from app.devices import DeviceService
from app.errors import ApiError
from app.main import create_app
from app.media_auto_sync import MediaAutoSyncService
from app.media_sync import MediaSyncService
from app.notifications import NotificationService
from tests.conftest import TEST_SECRET, sign_headers

NOW = int(time.time())
ADMIN = "adep@foxmail.com"
READONLY = "readonly@example.com"


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_root=tmp_path / "data",
        gateway_secret=TEST_SECRET,
        public_base_url="https://box.adep.top",
        album_roots=("/emuMMC/SD00/Nintendo/Album",),
    )


def _seed_device(
    conn: sqlite3.Connection,
    device_id: str,
    *,
    status: str = "online",
    last_seen: int = NOW,
) -> None:
    conn.execute(
        "INSERT INTO devices (device_id, token_hash, token_hint, name, source, created_at,"
        " last_seen_at, status) VALUES (?, ?, ?, '', 'self', ?, ?, ?)",
        (device_id, "hash", "hint", NOW, last_seen, status),
    )


def _set(settings: Settings, mapping: dict[str, Any]) -> None:
    conn = connect(settings.db_path)
    try:
        write_settings(conn, mapping)
        conn.commit()
    finally:
        conn.close()


def _seed_running_sync(conn: sqlite3.Connection, device_id: str) -> None:
    conn.execute(
        "INSERT INTO device_media_sync (device_id, state, last_cursor, last_sync_at, last_summary,"
        " walk_cursor, pending_count, error, updated_at)"
        " VALUES (?, 'running', 0, 0, '{}', '{}', 0, '', ?)",
        (device_id, NOW),
    )


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return _make_settings(tmp_path)


@pytest.fixture()
def client(settings: Settings) -> Iterator[TestClient]:
    initialize_database(settings)
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture()
def services(settings: Settings) -> Any:
    initialize_database(settings)
    devices = DeviceService(settings)
    media = MediaSyncService(settings, devices=devices)
    media._auto_driver = False
    notifier = NotificationService(settings)
    auto = MediaAutoSyncService(
        settings, devices=devices, media_sync=media, notifier=notifier
    )
    return type(
        "S",
        (),
        {"devices": devices, "media": media, "notifier": notifier, "auto": auto},
    )()


def _admin_headers(method: str, path: str, email: str = ADMIN) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers["X-Adep-Email"] = email
    return headers


# —— 默认值 / 门控 ——


def test_defaults_are_conservative(client: TestClient) -> None:
    resp = client.get("/api/settings", headers=_admin_headers("GET", "/api/settings"))
    assert resp.status_code == 200
    s = resp.json()["settings"]
    assert s["media.auto_sync_enabled"] is False
    assert s["media.auto_sync_interval_minutes"] == 360
    assert s["media.auto_sync_subdir"] == ""
    assert s["media.auto_sync_limit"] == 0


def test_disabled_tick_does_not_trigger(services: Any, settings: Settings) -> None:
    conn = connect(settings.db_path)
    _seed_device(conn, "sw-off")
    conn.commit()
    conn.close()

    started: list[dict[str, Any]] = []
    def fake_start(device_id: str, **kw: Any) -> dict[str, Any]:
        started.append({"device_id": device_id, **kw})
        return {"queued": True}

    services.media.start_sync = fake_start

    result = services.auto.run_scheduled()

    assert result == {"skipped": "disabled", "devices": {}}
    assert started == []
    conn = connect(settings.db_path)
    assert read_setting(conn, "media.auto_sync.state") is None
    conn.close()


def test_not_due_skips(services: Any, settings: Settings) -> None:
    conn = connect(settings.db_path)
    _seed_device(conn, "sw-1")
    conn.commit()
    conn.close()
    _set(settings, {"media.auto_sync_enabled": True, "media.auto_sync_interval_minutes": 360})

    # 上一轮刚跑过：未到间隔。
    _set(settings, {"media.auto_sync.state": {"last_run_at": NOW, "last_result": "ok", "devices": {}}})

    started: list[dict[str, Any]] = []
    def fake_start(device_id: str, **kw: Any) -> dict[str, Any]:
        started.append({"device_id": device_id, **kw})
        return {"queued": True}

    services.media.start_sync = fake_start

    result = services.auto.run_scheduled()

    assert result["skipped"] == "not_due"
    assert started == []
    state = read_setting(connect(settings.db_path), "media.auto_sync.state")
    assert state is not None
    assert state["last_result"] == "skipped"
    assert state["last_reason"] == "not_due"


def test_due_triggers_online_device(services: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = connect(settings.db_path)
    _seed_device(conn, "sw-1")
    conn.commit()
    conn.close()
    _set(
        settings,
        {
            "media.auto_sync_enabled": True,
            "media.auto_sync_interval_minutes": 360,
            "media.auto_sync_subdir": "2026",
            "media.auto_sync_limit": 12,
        },
    )
    # 上一轮在 400 分钟前，已越过 360 分钟间隔。
    _set(settings, {"media.auto_sync.state": {"last_run_at": NOW - 400 * 60, "last_result": "ok", "devices": {}}})

    started: list[dict[str, Any]] = []
    def fake_start(device_id: str, **kw: Any) -> dict[str, Any]:
        started.append({"device_id": device_id, **kw})
        return {"queued": True}

    services.media.start_sync = fake_start

    result = services.auto.run_scheduled()

    assert result["result"] == "ok"
    assert len(started) == 1
    assert started[0]["subdir"] == "2026"
    assert started[0]["limit"] == 12
    assert started[0]["actor"] == "scheduled"

    state = read_setting(connect(settings.db_path), "media.auto_sync.state")
    assert state is not None
    assert state["last_run_at"] >= NOW
    assert state["devices"]["sw-1"]["status"] == "triggered"
    status = services.auto.status()
    assert status["next_due_at"] == state["last_run_at"] + 360 * 60
    assert status["last_result"] == "ok"


def test_unlimited_limit_passes_none(services: Any, settings: Settings) -> None:
    conn = connect(settings.db_path)
    _seed_device(conn, "sw-1")
    conn.commit()
    conn.close()
    _set(settings, {"media.auto_sync_enabled": True, "media.auto_sync_limit": 0})

    started: list[dict[str, Any]] = []
    def fake_start(device_id: str, **kw: Any) -> dict[str, Any]:
        started.append({"device_id": device_id, **kw})
        return {"queued": True}

    services.media.start_sync = fake_start

    services.auto.run_scheduled()

    assert started[0]["limit"] is None


# —— 在途 / 离线 / 失败 ——


def test_in_progress_skipped(services: Any, settings: Settings) -> None:
    conn = connect(settings.db_path)
    _seed_device(conn, "sw-1")
    _seed_running_sync(conn, "sw-1")
    conn.commit()
    conn.close()
    _set(settings, {"media.auto_sync_enabled": True})

    started: list[dict[str, Any]] = []
    def fake_start(device_id: str, **kw: Any) -> dict[str, Any]:
        started.append({"device_id": device_id, **kw})
        return {"queued": True}

    services.media.start_sync = fake_start

    result = services.auto.run_scheduled()

    assert result["devices"]["sw-1"]["reason"] == "in_progress"
    assert started == []


def test_offline_skips_no_block_no_notify(services: Any, settings: Settings) -> None:
    conn = connect(settings.db_path)
    _seed_device(conn, "sw-off", status="offline", last_seen=NOW - 600)
    _seed_device(conn, "sw-on")
    conn.commit()
    conn.close()
    _set(settings, {"media.auto_sync_enabled": True})

    started: list[dict[str, Any]] = []
    notifications: list[dict[str, Any]] = []
    def fake_start(device_id: str, **kw: Any) -> dict[str, Any]:
        started.append({"device_id": device_id, **kw})
        return {"queued": True}

    def fake_notify(**kw: Any) -> dict[str, Any]:
        notifications.append(kw)
        return {"delivery": "sent"}

    services.media.start_sync = fake_start
    services.notifier.notify = fake_notify

    result = services.auto.run_scheduled()

    assert result["devices"]["sw-off"]["reason"] == "offline"
    assert result["devices"]["sw-on"]["status"] == "triggered"
    # 离线跳过不另发告警（与既有离线巡检口径不双发）。
    assert notifications == []
    assert [kw["device_id"] for kw in started] == ["sw-on"]


def test_failure_does_not_block_and_uses_dedup_key(
    services: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = connect(settings.db_path)
    _seed_device(conn, "sw-bad")
    _seed_device(conn, "sw-good")
    conn.commit()
    conn.close()
    _set(settings, {"media.auto_sync_enabled": True})

    clock = {"v": NOW}
    monkeypatch.setattr(mas_mod, "_now", lambda: clock["v"])
    notifications: list[dict[str, Any]] = []

    def fake_start(device_id: str, **_kw: Any) -> dict[str, Any]:
        if device_id == "sw-bad":
            raise ApiError(500, "TSB_SYNC_FAILED", "boom")
        return {"queued": True}

    services.media.start_sync = fake_start

    def fake_notify(**kw: Any) -> dict[str, Any]:
        notifications.append(kw)
        return {"delivery": "unconfigured"}

    services.notifier.notify = fake_notify

    result = services.auto.run_scheduled()

    assert result["devices"]["sw-bad"]["status"] == "failed"
    assert result["devices"]["sw-good"]["status"] == "triggered"
    assert len(notifications) == 1
    assert notifications[0]["dedup_key"] == "media_auto_sync:fail:sw-bad"
    assert notifications[0]["device_id"] == "sw-bad"

    # 第二轮仍失败：越过间隔后再次到期，复用同一去重键，不换键、不另起告警口径。
    notifications.clear()
    clock["v"] += 360 * 60 + 10
    conn = connect(settings.db_path)
    conn.execute("UPDATE devices SET last_seen_at = ?", (clock["v"],))
    conn.commit()
    conn.close()
    result2 = services.auto.run_scheduled()
    assert result2["devices"]["sw-bad"]["status"] == "failed"
    assert len(notifications) == 1
    assert notifications[0]["dedup_key"] == "media_auto_sync:fail:sw-bad"


# —— HTTP 门禁 / 审计 / 校验 ——


def test_enable_requires_confirmed_and_writes_audit(client: TestClient, settings: Settings) -> None:
    # 未带 confirmed：400 二次确认门禁。
    denied = client.put(
        "/api/settings",
        json={"settings": {"media.auto_sync_enabled": True}},
        headers=_admin_headers("PUT", "/api/settings"),
    )
    assert denied.status_code == 400
    assert denied.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"

    approved = client.put(
        "/api/settings",
        json={"confirmed": True, "settings": {"media.auto_sync_enabled": True}},
        headers=_admin_headers("PUT", "/api/settings"),
    )
    assert approved.status_code == 200

    conn = connect(settings.db_path)
    row = conn.execute(
        "SELECT action, detail FROM audit_logs WHERE action = 'media.auto_sync_enabled'"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    assert row is not None
    assert "定时相册" in row["detail"]

    # 开启后调整间隔：写 config 审计。
    changed = client.put(
        "/api/settings",
        json={"settings": {"media.auto_sync_interval_minutes": 120}},
        headers=_admin_headers("PUT", "/api/settings"),
    )
    assert changed.status_code == 200
    conn = connect(settings.db_path)
    row = conn.execute(
        "SELECT action FROM audit_logs WHERE action = 'media.auto_sync_config' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    assert row is not None

    # 关闭：写 disabled 审计。
    off = client.put(
        "/api/settings",
        json={"settings": {"media.auto_sync_enabled": False}},
        headers=_admin_headers("PUT", "/api/settings"),
    )
    assert off.status_code == 200
    conn = connect(settings.db_path)
    row = conn.execute(
        "SELECT action FROM audit_logs WHERE action = 'media.auto_sync_disabled' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    assert row is not None


def test_readonly_write_is_403(client: TestClient) -> None:
    resp = client.put(
        "/api/settings",
        json={"settings": {"media.auto_sync_enabled": True}},
        headers=_admin_headers("PUT", "/api/settings", READONLY),
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"


def test_settings_validation(client: TestClient) -> None:
    def put(body: dict[str, Any]) -> Any:
        return client.put(
            "/api/settings", json={"settings": body}, headers=_admin_headers("PUT", "/api/settings")
        )

    assert put({"media.auto_sync_interval_minutes": 0}).status_code == 400
    assert put({"media.auto_sync_interval_minutes": 1441}).status_code == 400
    assert put({"media.auto_sync_interval_minutes": "abc"}).status_code == 400
    assert put({"media.auto_sync_subdir": "../escape"}).status_code == 400
    assert put({"media.auto_sync_subdir": "a/../../b"}).status_code == 400
    assert put({"media.auto_sync_limit": 51}).status_code == 400
    assert put({"media.auto_sync_limit": -1}).status_code == 400
    assert put({"media.auto_sync_limit": "x"}).status_code == 400
    # 合法值通过；空 subdir 表示相册根。
    ok = put({"media.auto_sync_interval_minutes": 30, "media.auto_sync_subdir": "", "media.auto_sync_limit": 20})
    assert ok.status_code == 200


def test_status_endpoint_readonly(client: TestClient) -> None:
    resp = client.get("/api/media-auto-sync/status", headers=_admin_headers("GET", "/api/media-auto-sync/status"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["enabled"] is False
    assert body["config"]["interval_minutes"] == 360
    assert body["config"]["subdir"] == ""
    assert body["config"]["limit"] == 0
    assert body["last_run_at"] is None
    assert body["next_due_at"] is None
    assert body["devices"] == {}


def test_loop_wiring_references_auto_sync_scheduled() -> None:
    """`_device_jobs_loop` 每轮确实调用 auto_sync.run_scheduled（后台常驻接线）。"""
    import inspect as _inspect

    from app import main as main_mod

    source = _inspect.getsource(main_mod._device_jobs_loop)
    assert "auto_sync.run_scheduled" in source
