"""I2 平台与设备健康面板单测（docs/17 §I I2）。

覆盖：聚合字段来自真实数据库 / 进程实测值、空态 null+reason、权限三档矩阵、
只读接口不写库、迁移差异口径、响应不含 token/secret/票据字段。
不连真机、不写生产库，全部用 tmp_path 本地夹具。
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.config import Settings
from app.db import connect, initialize_database, write_settings
from app.main import create_app
from app.observability import ObservabilityService
from tests.conftest import sign_headers

NOW = int(time.time())


@pytest.fixture(autouse=True)
def _freeze_obs_clock(monkeypatch: pytest.MonkeyPatch):
    """固定观测时钟：所有用例的时间锚点（模块级 NOW）与 ``observability._now()`` 同源。

    避免「导入时刻 NOW」与「查询时刻真实时钟」漂移（如进程/流水线排队跨窗口、系统时钟跳变）
    导致样本窗口判空（docs/13 §39 时序敏感 flake）。每次用例重取 NOW 并注入同一时钟。
    """
    global NOW
    NOW = int(time.time())
    from app import observability as obs_mod

    monkeypatch.setattr(obs_mod, "_now", lambda: NOW)
    yield


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_root=tmp_path / "data",
        gateway_secret="test-gateway-secret-0123456789",
    )


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return _make_settings(tmp_path)


@pytest.fixture(autouse=True)
def _isolated_diag_cache() -> Iterator[None]:
    # diag_log_cache 是进程内单例；隔离前后清空，避免其他用例残留的日志缓存污染断言
    from app import diag_log_cache

    diag_log_cache.clear()
    yield
    diag_log_cache.clear()


@pytest.fixture()
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def _seed_device(conn, device_id: str, status: str, last_seen: int, firmware: str = "") -> None:
    conn.execute(
        "INSERT INTO devices (device_id, token_hash, token_hint, name, source, created_at,"
        " last_seen_at, status, firmware) VALUES (?, ?, '', '', 'self', ?, ?, ?, ?)",
        (device_id, "hash", NOW, last_seen, status, firmware),
    )


def _seed_task(conn, *, device_id: str, state: str, result_code: int = 0, result_msg: str = "") -> None:
    conn.execute(
        "INSERT INTO device_tasks (device_id, action, state, result_code, result_msg, retries,"
        " created_at, updated_at, detail) VALUES (?, 'install', ?, ?, ?, 0, ?, ?, '{}')",
        (device_id, state, result_code, result_msg, NOW, NOW),
    )


def _seed_job(
    conn,
    *,
    device_id: str,
    state: str,
    convert_state: str = "done",
    error: str = "",
    started_at: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO device_download_jobs (device_id, torrent_task_id, title, file_name, source_format,"
        " converted_format, convert_state, convert_error, convert_mode, state, error, convert_bytes,"
        " convert_progress, created_at, updated_at, convert_started_at) VALUES (?, 1, 't',"
        " 'f.nsp', 'nsp', 'nsp', ?, ?, 'after_download', ?, ?, 0, 0, ?, ?, ?)",
        (device_id, convert_state, error, state, error, NOW, NOW, started_at),
    )


def _seed_snapshot(conn, device_id: str, free: int, total: int) -> None:
    conn.execute(
        "INSERT INTO device_storage_snapshots (device_id, captured_at, sd_free, sd_total, sd_mounted, source)"
        " VALUES (?, ?, ?, ?, 1, 'heartbeat')",
        (device_id, NOW, free, total),
    )


def _seed_latency_task(
    conn,
    *,
    device_id: str,
    state: str,
    created_at: int,
    updated_at: int,
    reported_at: int | None = None,
    device_firmware: str | None = None,
    picked_at: int | None = None,
    poll_gap_sec: int | None = None,
    clock_offset_sec: float | None = None,
) -> None:
    conn.execute(
        "INSERT INTO device_tasks (device_id, action, state, result_code, result_msg, retries,"
        " created_at, updated_at, reported_at, detail, device_firmware, picked_at, poll_gap_sec,"
        " clock_offset_sec) VALUES (?, 'install', ?, 0, '', 0, ?, ?, ?, '{}', ?, ?, ?, ?)",
        (
            device_id, state, created_at, updated_at, reported_at, device_firmware,
            picked_at, poll_gap_sec, clock_offset_sec,
        ),
    )


def _seed_fixture(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-online", "online", NOW)
        _seed_device(conn, "switch-offline", "offline", NOW - 600)
        _seed_task(conn, device_id="switch-online", state="done")
        _seed_task(conn, device_id="switch-online", state="done")
        _seed_task(conn, device_id="switch-online", state="failed", result_code=56, result_msg="timeout 超时")
        _seed_job(conn, device_id="switch-online", state="done", started_at=NOW - 120)
        _seed_job(conn, device_id="switch-online", state="done", started_at=NOW - 60)
        _seed_job(conn, device_id="switch-online", state="failed", convert_state="convert_failed", error="hash mismatch")
        _seed_snapshot(conn, "switch-online", 100 * 1024 * 1024, 32 * 1024**3)
        conn.commit()
    finally:
        conn.close()


def _walk_keys(node: Any) -> set[str]:
    if isinstance(node, dict):
        return set(node.keys()) | {k for v in node.values() for k in _walk_keys(v)}
    if isinstance(node, list):
        return {k for v in node for k in _walk_keys(v)}
    return set()


# —— 权限矩阵 ——


def test_health_panel_permission_matrix(client: TestClient) -> None:
    # 匿名：无网关身份头 → 401
    anonymous = client.get("/api/health-panel")
    assert anonymous.status_code == 401
    assert anonymous.json()["error"]["code"].startswith("TSB_AUTH_")

    # 只读身份：非管理员 → 403
    readonly = client.get(
        "/api/health-panel",
        headers=sign_headers(method="GET", path="/api/health-panel", email="readonly@example.com"),
    )
    assert readonly.status_code == 403
    assert readonly.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"

    # 管理员：200
    admin = client.get(
        "/api/health-panel",
        headers=sign_headers(method="GET", path="/api/health-panel"),
    )
    assert admin.status_code == 200, admin.text


# —— 聚合字段完整性 / 真实数据源 ——


def test_health_panel_aggregates_real_rows(settings: Settings, client: TestClient) -> None:
    _seed_fixture(settings)
    resp = client.get(
        "/api/health-panel",
        headers=sign_headers(method="GET", path="/api/health-panel"),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    # 版本 / 构建：来自包版本与 TSB_BUILD_* 环境变量（夹具未设 → 缺省值）
    assert body["version"]["version"] == __version__
    assert set(body["version"]["build"].keys()) == {"ref", "commit", "time"}
    assert body["version"]["build"]["ref"] == "dev"
    assert body["version"]["build"]["commit"] == "unknown"

    # 迁移状态：代码清单 vs 已应用
    migrations = body["migrations"]
    assert migrations["applied_count"] == migrations["code_count"]
    assert migrations["latest_applied"] == "036_device_task_clock_offset"
    assert migrations["status"] == "ok"
    assert migrations["missing_in_db"] == []
    assert migrations["extra_in_db"] == []
    assert migrations["reason"] is None

    # 在线率：来自 devices.status
    devices = body["devices"]
    assert devices["total"] == 2
    assert devices["online"] == 1
    assert devices["offline"] == 1
    assert devices["online_rate"] == 0.5

    # 任务 / Job 成功率：复用既有聚合
    assert body["tasks"]["done"] == 2
    assert body["tasks"]["failed"] == 1
    assert body["tasks"]["success_rate"] == pytest.approx(2 / 3, abs=1e-4)
    assert body["download_jobs"]["done"] == 2
    assert body["download_jobs"]["failed"] == 1

    # 转换耗时来自真实时间戳；历史无 RSS 采样 → 峰值内存 null，不伪造
    conversion = body["conversion"]
    assert conversion["sample_count"] == 2
    assert conversion["avg_duration_sec"] == 90.0
    assert conversion["peak_memory_rss"] is None
    assert conversion["memory_sampling"] == "none"

    # 存储快照来自 device_storage_snapshots
    assert body["storage"]["sample_count"] == 1
    assert body["storage"]["latest"]["sd_free"] == 100 * 1024 * 1024

    # 日志缓存：夹具无缓存 → 空计数 + reason，不伪造字节
    logs = body["logs"]
    assert logs["cached_devices"] == 0
    assert logs["total_tail_bytes"] is None
    assert logs["total_tail_lines"] is None
    assert logs["reason"]


# —— 空态：null + reason，不用 0 / 假值填充 ——


def test_health_panel_conversion_uses_finished_anchor_even_if_job_not_done(
    settings: Settings, client: TestClient
) -> None:
    """迁移 033：转换完成即可计入耗时/峰值内存，不要求 job 已 done（已派发/安装中同样统计）。"""
    conn = connect(settings.db_path)
    try:
        # 关键：dispatched 行必须挂一个仍在途的 device_tasks 行，否则 TestClient 生命周期里的
        # 后台 ``sync_download_jobs`` 会把「device_task_id 为空」的 dispatched job 判失败并
        # 清掉 convert_started_at（docs/13 §39 时序 flake 的真实根因）。
        cur = conn.execute(
            "INSERT INTO device_tasks (device_id, action, state, result_code, result_msg, retries,"
            " created_at, updated_at, detail) VALUES (?, 'install', 'installing', 0, '', 0, ?, ?, '{}')",
            ("switch-online", NOW, NOW),
        )
        task_id = cur.lastrowid
        conn.execute(
            "INSERT INTO device_download_jobs (device_id, torrent_task_id, device_task_id, title, file_name,"
            " source_format, converted_format, convert_state, convert_mode, state, convert_bytes,"
            " convert_progress, created_at, updated_at, convert_started_at, convert_finished_at,"
            " peak_memory_rss) VALUES (?, 1, ?, 'real', 'real.nsp', 'nsz', 'nsp', 'done',"
            " 'after_download', 'dispatched', 100, 1.0, ?, ?, ?, ?, ?)",
            ("switch-online", task_id, NOW, NOW + 500, NOW, NOW + 42, 123 * 1024 * 1024),
        )
        conn.commit()
    finally:
        conn.close()
    resp = client.get("/api/health-panel", headers=sign_headers(method="GET", path="/api/health-panel"))
    assert resp.status_code == 200, resp.text
    conv = resp.json()["conversion"]
    assert conv["sample_count"] == 1
    assert conv["avg_duration_sec"] == 42.0
    assert conv["median_duration_sec"] == 42
    assert conv["max_duration_sec"] == 42.0
    assert conv["peak_memory_rss"] == 123 * 1024 * 1024
    assert conv["memory_sampling"] == "rss"


def test_health_panel_empty_state_returns_null_and_reason(client: TestClient) -> None:
    resp = client.get(
        "/api/health-panel",
        headers=sign_headers(method="GET", path="/api/health-panel"),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["devices"]["total"] == 0
    assert body["devices"]["online_rate"] is None
    assert body["devices"]["reason"]

    assert body["tasks"]["total"] == 0
    assert body["tasks"]["success_rate"] is None
    assert body["download_jobs"]["total"] == 0
    assert body["download_jobs"]["success_rate"] is None

    assert body["conversion"]["sample_count"] == 0
    assert body["conversion"]["avg_duration_sec"] is None
    assert body["conversion"]["peak_memory_rss"] is None

    assert body["storage"]["points"] == []
    assert body["logs"]["reason"]


# —— 只读：接口不写库 ——


def _db_snapshot(settings: Settings) -> dict[str, Any]:
    conn = connect(settings.db_path)
    try:
        settings_rows = conn.execute("SELECT key, value FROM settings ORDER BY key").fetchall()
        migrations = conn.execute("SELECT version, applied_at FROM schema_migrations ORDER BY version").fetchall()
        counts = {
            "devices": int(conn.execute("SELECT COUNT(*) AS c FROM devices").fetchone()["c"]),
            "tasks": int(conn.execute("SELECT COUNT(*) AS c FROM device_tasks").fetchone()["c"]),
            "jobs": int(conn.execute("SELECT COUNT(*) AS c FROM device_download_jobs").fetchone()["c"]),
        }
        return {
            "settings": [(r["key"], r["value"]) for r in settings_rows],
            "migrations": [(r["version"], r["applied_at"]) for r in migrations],
            "counts": counts,
        }
    finally:
        conn.close()


def test_health_panel_does_not_write_database(settings: Settings) -> None:
    # 服务层直调（绕过 HTTP 与后台告警巡检线程），聚合方法只发 SELECT，不写 settings / 事件 / 计数表。
    _seed_fixture(settings)
    svc = ObservabilityService(settings)
    before = _db_snapshot(settings)
    svc.health_panel()
    svc.health_panel()
    after = _db_snapshot(settings)
    assert after == before


# —— 迁移差异口径 ——


def _in_memory_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at INTEGER NOT NULL)")
    return conn


def test_migration_status_behind_when_code_has_unapplied(settings: Settings) -> None:
    initialize_database(settings)
    svc = ObservabilityService(settings)
    conn = _in_memory_conn()
    try:
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", ("001_init", NOW))
        status = svc._migration_status(conn)
    finally:
        conn.close()
    assert status["status"] == "behind"
    assert status["applied_count"] == 1
    assert len(status["missing_in_db"]) == status["code_count"] - 1
    assert status["extra_in_db"] == []
    assert status["reason"]


def test_migration_status_ahead_when_db_has_unknown_version(settings: Settings) -> None:
    initialize_database(settings)
    svc = ObservabilityService(settings)
    conn = _in_memory_conn()
    try:
        for version in svc._code_migration_versions():
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", (version, NOW))
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", ("999_fake_future", NOW))
        status = svc._migration_status(conn)
    finally:
        conn.close()
    assert status["status"] == "ahead"
    assert status["extra_in_db"] == ["999_fake_future"]
    assert status["missing_in_db"] == []
    assert status["reason"]


# —— 脱敏：响应不泄露 token / secret / 票据 / 密钥字段 ——


def test_health_panel_response_excludes_sensitive_fields(settings: Settings, client: TestClient) -> None:
    _seed_fixture(settings)
    resp = client.get(
        "/api/health-panel",
        headers=sign_headers(method="GET", path="/api/health-panel"),
    )
    body = resp.json()
    keys = _walk_keys(body)
    assert not {"token", "token_hash", "token_hint", "secret", "password", "ticket", "ticket_hash"} & keys
    raw = repr(body)
    assert "secret-token" not in raw
    assert "password" not in raw.lower()


# —— J2 设备通道延迟可观测（docs/17 §J J2）——


def test_device_latency_empty_state_returns_null_and_note(client: TestClient) -> None:
    resp = client.get(
        "/api/health-panel",
        headers=sign_headers(method="GET", path="/api/health-panel"),
    )
    assert resp.status_code == 200, resp.text
    latency = resp.json()["device_latency"]

    assert latency["window_min"] == 30
    assert latency["samples"] == 0
    assert latency["phases"] == {
        "dispatch_to_pickup": None,
        "pickup_to_report": None,
        "total": None,
    }
    assert latency["note"]
    # K1：空态同样返回 current_firmware/by_firmware 字段，不伪造分组
    assert latency["current_firmware"] is None
    assert latency["by_firmware"] == {}
    # L1：空态 poll_gap 同样为 None，不伪造退避样本
    assert latency["poll_gap"] is None
    # 空态不伪造任何分位/最大值
    assert "p50_sec" not in repr(latency["phases"])


def test_device_latency_aggregates_percentiles_and_missing_anchor(settings: Settings, client: TestClient) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        # 三条终态任务：总耗时 20 / 30 / 60 秒；updated_at 代理拾取锚点
        _seed_latency_task(
            conn, device_id="switch-online", state="done",
            created_at=NOW - 100, updated_at=NOW - 90, reported_at=NOW - 80,
        )
        _seed_latency_task(
            conn, device_id="switch-online", state="done",
            created_at=NOW - 200, updated_at=NOW - 180, reported_at=NOW - 170,
        )
        _seed_latency_task(
            conn, device_id="switch-online", state="failed",
            created_at=NOW - 300, updated_at=NOW - 240, reported_at=NOW - 240,
        )
        # 在途任务：无 reported_at，不计入总耗时/拾取→回包，仅计入派发→拾取
        _seed_latency_task(
            conn, device_id="switch-online", state="installing",
            created_at=NOW - 50, updated_at=NOW - 40, reported_at=None,
        )
        conn.commit()
    finally:
        conn.close()

    resp = client.get(
        "/api/health-panel",
        headers=sign_headers(method="GET", path="/api/health-panel"),
    )
    assert resp.status_code == 200, resp.text
    latency = resp.json()["device_latency"]

    assert latency["samples"] == 3
    assert latency["window_min"] == 30

    total = latency["phases"]["total"]
    assert total["sample_count"] == 3
    assert total["p50_sec"] == 30.0
    assert total["p95_sec"] == 57.0
    assert total["max_sec"] == 60.0
    assert total["note"]

    pickup = latency["phases"]["dispatch_to_pickup"]
    # 3 条终态 + 1 条在途，均有 created_at/updated_at
    assert pickup["sample_count"] == 4
    assert pickup["p50_sec"] is not None
    assert pickup["note"]
    # L1：没有 picked_at 的旧行全部走 updated_at 代理锚点，real 计数为 0
    assert pickup["real_anchor_count"] == 0
    assert pickup["proxy_anchor_count"] == 4
    assert pickup["real_p50_sec"] is None
    assert pickup["proxy_p50_sec"] is not None

    pickup_to_report = latency["phases"]["pickup_to_report"]
    assert pickup_to_report["sample_count"] == 3
    assert pickup_to_report["max_sec"] == 10.0

    # 在途任务无 reported_at：总耗时口径不出现该样本
    assert all(t["sample_count"] <= 3 for t in (total, pickup_to_report))


def test_device_latency_prefers_real_picked_at_anchor(
    settings: Settings, client: TestClient
) -> None:
    """L1（迁移 035）：有 picked_at 时用真实锚点，缺则回退 updated_at 代理，两者分别计数。

    构造：真实锚点任务 created→picked 2s、picked→reported 3s（总 5s）；
    另一条代理任务 created→updated 10s、updated→reported 10s（总 20s）。
    真实样本不得被代理值稀释：real_p50 只按真实样本算。
    """
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_latency_task(
            conn, device_id="switch-online", state="done",
            created_at=NOW - 100, updated_at=NOW - 95, reported_at=NOW - 95,
            picked_at=NOW - 98, poll_gap_sec=4,
        )
        _seed_latency_task(
            conn, device_id="switch-online", state="done",
            created_at=NOW - 300, updated_at=NOW - 290, reported_at=NOW - 280,
        )
        conn.commit()
    finally:
        conn.close()

    resp = client.get("/api/health-panel", headers=sign_headers(method="GET", path="/api/health-panel"))
    assert resp.status_code == 200, resp.text
    latency = resp.json()["device_latency"]

    assert latency["samples"] == 2
    pickup = latency["phases"]["dispatch_to_pickup"]
    # 真实样本：picked-created=2s；代理样本：updated-created=10s
    assert pickup["real_anchor_count"] == 1 and pickup["proxy_anchor_count"] == 1
    assert pickup["sample_count"] == 2
    assert pickup["real_p50_sec"] == 2.0
    assert pickup["proxy_p50_sec"] == 10.0
    assert pickup["p50_sec"] == 6.0  # 合并中位数 (2+10)/2，仅供总览参考
    assert pickup["note"]

    p2r = latency["phases"]["pickup_to_report"]
    # 真实：reported-picked=3s；代理：reported-updated=10s
    assert p2r["real_p50_sec"] == 3.0
    assert p2r["proxy_p50_sec"] == 10.0

    # 总耗时口径不变
    assert latency["phases"]["total"]["p50_sec"] == 12.5

    # poll_gap 只对上报了该字段的行出数
    gap = latency["poll_gap"]
    assert gap["sample_count"] == 1
    assert gap["p50_sec"] == 4.0
    assert gap["max_sec"] == 4.0
    assert gap["note"]


def test_device_latency_picked_at_before_created_is_ignored(
    settings: Settings, client: TestClient
) -> None:
    """L1：picked_at 早于 created_at（时钟回拨/伪造）的行不得进入真实样本，回退代理。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_latency_task(
            conn, device_id="switch-online", state="done",
            created_at=NOW - 100, updated_at=NOW - 90, reported_at=NOW - 80,
            picked_at=NOW - 500,
        )
        conn.commit()
    finally:
        conn.close()

    resp = client.get("/api/health-panel", headers=sign_headers(method="GET", path="/api/health-panel"))
    assert resp.status_code == 200, resp.text
    latency = resp.json()["device_latency"]
    pickup = latency["phases"]["dispatch_to_pickup"]
    assert pickup["real_anchor_count"] == 0
    assert pickup["proxy_anchor_count"] == 1
    assert latency["poll_gap"]["sample_count"] == 0


def test_device_latency_groups_by_firmware_and_isolates_unknown(
    settings: Settings, client: TestClient
) -> None:
    """K1（迁移 034）：按 device_tasks.device_firmware 分组；旧行 NULL 归 unknown，不混入当前固件。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-fw", "online", NOW, firmware="v48")
        _seed_latency_task(
            conn, device_id="switch-fw", state="done",
            created_at=NOW - 100, updated_at=NOW - 95, reported_at=NOW - 90, device_firmware="v48",
        )
        _seed_latency_task(
            conn, device_id="switch-fw", state="done",
            created_at=NOW - 200, updated_at=NOW - 190, reported_at=NOW - 180, device_firmware="v48",
        )
        _seed_latency_task(
            conn, device_id="switch-fw", state="done",
            created_at=NOW - 150, updated_at=NOW - 120, reported_at=NOW - 50, device_firmware=None,
        )
        conn.commit()
    finally:
        conn.close()

    resp = client.get("/api/health-panel", headers=sign_headers(method="GET", path="/api/health-panel"))
    assert resp.status_code == 200, resp.text
    latency = resp.json()["device_latency"]

    assert latency["samples"] == 3
    assert latency["phases"]["total"]["p50_sec"] == 20.0
    assert latency["phases"]["total"]["max_sec"] == 100.0
    assert latency["current_firmware"] == "v48"

    by = latency["by_firmware"]
    assert set(by.keys()) == {"v48", "unknown"}
    v48 = by["v48"]
    assert v48["samples"] == 2 and v48["is_current"] is True and v48["unknown"] is False
    assert v48["phases"]["total"]["p50_sec"] == 15.0
    assert v48["phases"]["total"]["max_sec"] == 20.0
    assert v48["phases"]["total"]["sample_count"] == 2
    unk = by["unknown"]
    assert unk["samples"] == 1 and unk["is_current"] is False and unk["unknown"] is True
    assert unk["phases"]["total"]["p50_sec"] == 100.0
    assert unk["note"]


def test_device_latency_window_filters_old_tasks(settings: Settings, client: TestClient) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        # 近 60 秒（默认 30 分钟窗口内）
        _seed_latency_task(
            conn, device_id="switch-online", state="done",
            created_at=NOW - 60, updated_at=NOW - 50, reported_at=NOW - 40,
        )
        # 1 小时前（默认窗口外）
        _seed_latency_task(
            conn, device_id="switch-online", state="done",
            created_at=NOW - 3600, updated_at=NOW - 3590, reported_at=NOW - 3580,
        )
        conn.commit()
    finally:
        conn.close()

    # 默认窗口 30 分钟：仅近期任务计入
    resp = client.get(
        "/api/health-panel",
        headers=sign_headers(method="GET", path="/api/health-panel"),
    )
    assert resp.status_code == 200, resp.text
    latency = resp.json()["device_latency"]
    assert latency["samples"] == 1
    assert latency["phases"]["total"]["sample_count"] == 1

    # 放大到 1440 分钟：两条都计入
    resp = client.get(
        "/api/health-panel?window_min=1440",
        headers=sign_headers(method="GET", path="/api/health-panel?window_min=1440"),
    )
    assert resp.status_code == 200, resp.text
    latency = resp.json()["device_latency"]
    assert latency["window_min"] == 1440
    assert latency["samples"] == 2
    assert latency["phases"]["total"]["sample_count"] == 2


def test_device_latency_invalid_window_min_rejected(client: TestClient) -> None:
    resp = client.get(
        "/api/health-panel?window_min=abc",
        headers=sign_headers(method="GET", path="/api/health-panel?window_min=abc"),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "TSB_INVALID_REQUEST"


def test_device_latency_permission_matrix(client: TestClient) -> None:
    # 匿名 401 / 只读 403：延迟块与整个健康面板一致，仅管理员可见
    anonymous = client.get("/api/health-panel")
    assert anonymous.status_code == 401
    readonly = client.get(
        "/api/health-panel",
        headers=sign_headers(method="GET", path="/api/health-panel", email="readonly@example.com"),
    )
    assert readonly.status_code == 403

    admin = client.get(
        "/api/health-panel",
        headers=sign_headers(method="GET", path="/api/health-panel"),
    )
    assert admin.status_code == 200, admin.text
    latency = admin.json()["device_latency"]
    assert latency is not None
    assert set(latency["phases"].keys()) == {"dispatch_to_pickup", "pickup_to_report", "total"}


# —— M1 设备通道健康分类（sleeping/suspect/backlog） ——


def _channel_health(client: TestClient, window_min: int = 30) -> dict[str, Any]:
    path = f"/api/health-panel?window_min={window_min}"
    response = client.get(path, headers=sign_headers(method="GET", path=path))
    assert response.status_code == 200, response.text
    return response.json()["channel_health"]


def _channel_of(payload: dict[str, Any], device_id: str) -> dict[str, Any]:
    return next(d for d in payload["devices"] if d["device_id"] == device_id)


def test_channel_health_ok_when_gaps_within_budget(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-ok", "online", NOW)
        for gap in (4, 6, 2):
            _seed_latency_task(
                conn,
                device_id="switch-ok",
                state="done",
                created_at=NOW - 60 + gap,
                updated_at=NOW - 60 + gap,
                reported_at=NOW - 60 + gap,
                picked_at=NOW - 60 + gap,
                poll_gap_sec=gap,
            )
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        payload = _channel_health(client)
    device = _channel_of(payload, "switch-ok")
    assert device["state"] == "ok"
    assert device["consecutive_anomalies"] == 0
    assert device["poll_gap"]["sample_count"] == 3
    assert payload["summary"]["ok"] >= 1
    assert payload["thresholds"]["gap_budget_sec"] == 28
    # 口径：thresholds 用短键（无 channel. 前缀），前端直接读取
    assert not any("." in key for key in payload["thresholds"])


def test_channel_health_sleeping_when_heartbeat_stale_and_polling_paused(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        # 现场回放：生产 #95/#96 的 1848s poll_gap + 心跳停止
        _seed_device(conn, "switch-asleep", "offline", NOW - 2400)
        _seed_latency_task(
            conn,
            device_id="switch-asleep",
            state="done",
            created_at=NOW - 1200,
            updated_at=NOW - 1152,
            reported_at=NOW - 1152,
            picked_at=NOW - 1152,
            poll_gap_sec=1848,
        )
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        payload = _channel_health(client)
    device = _channel_of(payload, "switch-asleep")
    assert device["state"] == "sleeping"
    assert "休眠" in device["explain"]
    assert device["last_seen_age_sec"] >= 2400
    assert device["poll_gap"]["max_sec"] == 1848
    assert payload["summary"]["sleeping"] == 1


def test_channel_health_suspect_when_heartbeat_fresh_but_gap_exceeds_triple_budget(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-suspect", "online", NOW - 5)
        for gap in (120, 90, 100):
            _seed_latency_task(
                conn,
                device_id="switch-suspect",
                state="done",
                created_at=NOW - 300,
                updated_at=NOW - 300 + gap,
                reported_at=NOW - 300 + gap,
                picked_at=NOW - 300 + gap,
                poll_gap_sec=gap,
            )
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        payload = _channel_health(client)
    device = _channel_of(payload, "switch-suspect")
    assert device["state"] == "suspect"
    assert device["consecutive_anomalies"] == 3
    assert "网络抖动或服务端异常" in device["explain"]


def test_channel_health_suspect_by_consecutive_anomalies_even_below_triple(settings: Settings) -> None:
    """单次超预算但连续 3 次（>预算 28s、未到 84s）也算 suspect。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-jitter", "online", NOW - 3)
        for gap in (40, 35, 45):
            _seed_latency_task(
                conn,
                device_id="switch-jitter",
                state="done",
                created_at=NOW - 200,
                updated_at=NOW - 200 + gap,
                reported_at=NOW - 200 + gap,
                picked_at=NOW - 200 + gap,
                poll_gap_sec=gap,
            )
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        payload = _channel_health(client)
    device = _channel_of(payload, "switch-jitter")
    assert device["state"] == "suspect"
    assert device["consecutive_anomalies"] == 3


def test_channel_health_backlog_when_pickup_ok_but_report_slow(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-backlog", "online", NOW - 4)
        for offset in (300, 260, 220):
            _seed_latency_task(
                conn,
                device_id="switch-backlog",
                state="done",
                created_at=NOW - offset,
                updated_at=NOW - offset + 2,
                reported_at=NOW - offset + 120,
                picked_at=NOW - offset + 2,
                poll_gap_sec=4,
            )
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        payload = _channel_health(client)
    device = _channel_of(payload, "switch-backlog")
    assert device["state"] == "backlog"
    assert device["dispatch_to_pickup_p50_sec"] == 2.0
    assert device["pickup_to_report_p50_sec"] == 118.0
    assert "积压" in device["explain"]


def test_channel_health_sleeping_takes_priority_over_stale_only(settings: Settings) -> None:
    """心跳过期但没有轮询停摆证据时不误判为 sleeping（按 suspect 保守提示）。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-quiet", "online", NOW - 600)
        _seed_latency_task(
            conn,
            device_id="switch-quiet",
            state="done",
            created_at=NOW - 700,
            updated_at=NOW - 690,
            reported_at=NOW - 690,
            picked_at=NOW - 690,
            poll_gap_sec=6,
        )
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        payload = _channel_health(client)
    device = _channel_of(payload, "switch-quiet")
    assert device["state"] == "suspect"
    assert device["poll_gap"]["max_sec"] == 6
    # O2 QA 修复：心跳过期的可疑文案不能自称「心跳新鲜」，也不该出现「阈值为空」这类兜底串
    assert "心跳新鲜" not in device["explain"]
    assert "心跳新鲜" not in device["reason"]
    assert "心跳已过期" in device["explain"]
    assert "阈值为空" not in device["reason"]
    assert device["explain"] == "心跳已过期且未见轮询停摆证据，可能刚休眠或断网，暂按可疑提示"


def test_channel_health_sleeping_survives_gap_sample_outside_window(settings: Settings) -> None:
    """O2 QA：生产 #95/#96 的 1848s gap 落出 30 分钟窗口后，离线设备仍应判休眠而不是降级成可疑。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-sleeping-old", "offline", NOW - 3600)
        _seed_latency_task(
            conn,
            device_id="switch-sleeping-old",
            state="done",
            created_at=NOW - 4200,
            updated_at=NOW - 2352,
            reported_at=NOW - 2352,
            picked_at=NOW - 2352,
            poll_gap_sec=1848,
            clock_offset_sec=-19.0,
        )
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        payload = _channel_health(client)
    device = _channel_of(payload, "switch-sleeping-old")
    assert device["state"] == "sleeping"
    assert "休眠" in device["explain"]
    assert "1848s" in device["reason"]
    # 窗口统计保持窗口口径（0 样本），窗口外证据单独给出
    assert device["poll_gap"]["sample_count"] == 0
    assert device["poll_gap"]["max_sec"] is None
    assert device["poll_gap"]["recent_max_sec"] == 1848
    assert payload["summary"]["sleeping"] == 1
    assert payload["summary"]["suspect"] == 0


def test_channel_health_backlog_with_v48_proxy_anchors(settings: Settings) -> None:
    """O2 QA：v48 无 picked_at 时按 updated/reported 代理锚点也应判 backlog（回包 88s）。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-backlog-proxy", "online", NOW - 5)
        conn.execute("UPDATE devices SET firmware = 'v48' WHERE device_id = 'switch-backlog-proxy'")
        for i in range(3):
            c = NOW - 500 + i * 30
            _seed_latency_task(
                conn,
                device_id="switch-backlog-proxy",
                state="done",
                created_at=c,
                updated_at=c + 2,
                reported_at=c + 90,
                device_firmware="v48",
                poll_gap_sec=4,
            )
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        payload = _channel_health(client)
    device = _channel_of(payload, "switch-backlog-proxy")
    assert device["state"] == "backlog"
    assert device["dispatch_to_pickup_p50_sec"] == 2.0
    assert device["pickup_to_report_p50_sec"] == 88.0
    assert "积压" in device["explain"]
    assert "回包 p50 88s" in device["reason"]
    assert payload["summary"]["backlog"] == 1


def test_channel_health_thresholds_come_from_settings(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-tuned", "online", NOW - 5)
        for gap in (60, 60, 60):
            _seed_latency_task(
                conn,
                device_id="switch-tuned",
                state="done",
                created_at=NOW - 300,
                updated_at=NOW - 240,
                reported_at=NOW - 240,
                picked_at=NOW - 240,
                poll_gap_sec=gap,
            )
        write_settings(conn, {"channel.suspect_gap_sec": 120, "channel.min_samples": 5})
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        payload = _channel_health(client)
    device = _channel_of(payload, "switch-tuned")
    assert payload["thresholds"]["suspect_gap_sec"] == 120
    assert payload["thresholds"]["min_samples"] == 5
    # 阈值放宽（suspect 120s）且连续异常门槛提到 5 后，60s 的间隔 3 个样本不再判 suspect
    assert device["state"] == "ok"
    assert device["consecutive_anomalies"] == 3

    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"channel.suspect_gap_sec": 84, "channel.min_samples": 3})
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        strict = _channel_of(_channel_health(client), "switch-tuned")
    assert strict["state"] == "suspect"


# —— N1 设备时钟偏差（time_sync）——


def _latency_of(client: TestClient, window_min: int = 30) -> dict[str, Any]:
    resp = client.get(
        f"/api/health-panel?window_min={window_min}",
        headers=sign_headers(method="GET", path=f"/api/health-panel?window_min={window_min}"),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["device_latency"]


def test_time_sync_null_without_samples(settings: Settings, client: TestClient) -> None:
    """无时钟偏差样本（旧行 NULL / 无任务）：time_sync=null + note，不伪造 0。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-old", "online", NOW - 5)
        # v48 旧任务：无 device_now → clock_offset_sec 为 NULL，不应被当成 0 偏差样本
        _seed_latency_task(
            conn,
            device_id="switch-old",
            state="done",
            created_at=NOW - 60,
            updated_at=NOW - 50,
            reported_at=NOW - 50,
            picked_at=NOW - 50,
            poll_gap_sec=4,
            clock_offset_sec=None,
        )
        conn.commit()
    finally:
        conn.close()
    latency = _latency_of(client)
    assert latency["time_sync"] is None
    assert latency["time_sync_note"] and "不回填" in latency["time_sync_note"]


def test_time_sync_median_absmax_and_null_rows_excluded(settings: Settings) -> None:
    """中位数/最大绝对偏差来自真实样本；NULL 旧行被排除，不参与计数。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-r46", "online", NOW - 5)
        for offset in (16.0, 16.0, 18.0):
            _seed_latency_task(
                conn,
                device_id="switch-r46",
                state="done",
                created_at=NOW - 120,
                updated_at=NOW - 100,
                reported_at=NOW - 100,
                picked_at=NOW - 100,
                poll_gap_sec=4,
                clock_offset_sec=offset,
            )
        # 旧行（NULL）不该被计入 sample_count
        _seed_latency_task(
            conn,
            device_id="switch-r46",
            state="done",
            created_at=NOW - 90,
            updated_at=NOW - 80,
            reported_at=NOW - 80,
            clock_offset_sec=None,
        )
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        latency = _latency_of(client)
    ts = latency["time_sync"]
    assert ts is not None
    assert ts["sample_count"] == 3
    assert ts["offset_sec"] == 16.0  # 中位数
    assert ts["abs_max_sec"] == 18.0
    assert ts["status"] == "notice"  # +16s 只落 notice，不告警
    assert ts["thresholds"] == {"notice_sec": 5, "warn_sec": 120}
    assert ts["last_at"] == NOW - 100
    assert "server now − device_now" in ts["note"]


def test_time_sync_status_boundaries(settings: Settings) -> None:
    """ok / notice / warn 边界：4→ok、5→notice、119→notice、120→warn（负偏差取绝对值）。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-b", "online", NOW - 5)
        conn.commit()
    finally:
        conn.close()

    def _with_offsets(offsets: list[float]) -> dict[str, Any]:
        conn = connect(settings.db_path)
        try:
            conn.execute("DELETE FROM device_tasks WHERE device_id = 'switch-b'")
            for offset in offsets:
                _seed_latency_task(
                    conn,
                    device_id="switch-b",
                    state="done",
                    created_at=NOW - 120,
                    updated_at=NOW - 100,
                    reported_at=NOW - 100,
                    clock_offset_sec=offset,
                )
            conn.commit()
        finally:
            conn.close()
        with TestClient(create_app(settings)) as client:
            return _latency_of(client)["time_sync"]

    assert _with_offsets([4.0, 4.0])["status"] == "ok"
    assert _with_offsets([5.0, 5.0])["status"] == "notice"
    assert _with_offsets([119.0, 119.0])["status"] == "notice"
    assert _with_offsets([120.0, 120.0])["status"] == "warn"
    assert _with_offsets([-130.0, -130.0])["status"] == "warn"
    assert _with_offsets([-130.0, -130.0])["offset_sec"] == -130.0


def test_time_sync_thresholds_come_from_settings(settings: Settings) -> None:
    """阈值走 settings：notice 调到 20s 后 +16s 变 ok；warn 调到 10s 后变 warn。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-tuned-clock", "online", NOW - 5)
        for _ in range(2):
            _seed_latency_task(
                conn,
                device_id="switch-tuned-clock",
                state="done",
                created_at=NOW - 120,
                updated_at=NOW - 100,
                reported_at=NOW - 100,
                clock_offset_sec=16.0,
            )
        write_settings(conn, {"clock.notice_sec": 20})
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        relaxed = _latency_of(client)["time_sync"]
    assert relaxed["status"] == "ok"
    assert relaxed["thresholds"] == {"notice_sec": 20, "warn_sec": 120}

    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"clock.notice_sec": 5, "clock.warn_sec": 10})
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        strict = _latency_of(client)["time_sync"]
    assert strict["status"] == "warn"
    assert strict["thresholds"]["warn_sec"] == 10


# —— P2 通道健康窗口语义（window_min / window_note / baseline）——


def test_channel_health_reports_window_and_note_for_each_window(settings: Settings) -> None:
    """接口显式回带 window_min 与 window_note；默认窗口不带 baseline。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-plain", "online", NOW - 5)
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        default = _channel_health(client)
        wide = _channel_health(client, window_min=1440)
    assert default["window_min"] == 30
    assert "30 分钟" in default["window_note"]
    assert "告警" in default["window_note"]
    assert "baseline" not in default
    assert wide["window_min"] == 1440
    assert "1440" in wide["window_note"]
    # 大窗口必须点明「历史统计、不是当下现场、告警按 30 分钟窗口」
    assert "30 分钟" in wide["window_note"]
    assert "告警" in wide["window_note"]
    assert wide["baseline"]["window_min"] == 30
    assert wide["baseline"]["differs"] is False
    assert wide["baseline"]["changed"] == []


def test_channel_health_window_min_clamped_like_latency(settings: Settings) -> None:
    """窗口钳制在 1–1440 分钟，客户端传超界值不放大查询范围。"""
    initialize_database(settings)
    with TestClient(create_app(settings)) as client:
        payload = _channel_health(client, window_min=99999)
    assert payload["window_min"] == 1440
    assert payload["baseline"]["window_min"] == 30


def test_channel_health_wide_window_suspect_but_baseline_ok(settings: Settings) -> None:
    """生产 #95/#96 现场回放：1848s 休眠 gap 在 1440 窗口判 suspect，30 分钟窗口仍 ok。

    这正是 §O 发现的两处说法不一致：接口需带 baseline 说明差异来自窗口外历史样本。
    """
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "sw-qodznsrvkt", "online", NOW - 3)
        _seed_latency_task(
            conn,
            device_id="sw-qodznsrvkt",
            state="done",
            created_at=NOW - 4000,
            updated_at=NOW - 2152,
            reported_at=NOW - 2152,
            picked_at=NOW - 2152,
            poll_gap_sec=1848,
        )
        for gap in (16, 3):
            _seed_latency_task(
                conn,
                device_id="sw-qodznsrvkt",
                state="done",
                created_at=NOW - 120 + gap,
                updated_at=NOW - 120 + gap,
                reported_at=NOW - 120 + gap,
                picked_at=NOW - 120 + gap,
                poll_gap_sec=gap,
            )
        conn.commit()
    finally:
        conn.close()
    with TestClient(create_app(settings)) as client:
        wide = _channel_health(client, window_min=1440)
        narrow = _channel_health(client)
    assert _channel_of(wide, "sw-qodznsrvkt")["state"] == "suspect"
    assert _channel_of(narrow, "sw-qodznsrvkt")["state"] == "ok"
    baseline = wide["baseline"]
    assert baseline["differs"] is True
    assert baseline["summary"]["ok"] == 1
    assert baseline["changed"] == [
        {"device_id": "sw-qodznsrvkt", "window_state": "suspect", "baseline_state": "ok"}
    ]
    assert "不一致" in baseline["note"]
    assert "不代表当前故障" in baseline["note"]


def test_health_panel_exposes_backup_summary(client: TestClient) -> None:
    # T3：健康面板并入只读备份汇总；默认关闭 → disabled，字段齐全且不伪造。
    resp = client.get(
        "/api/health-panel",
        headers=sign_headers(method="GET", path="/api/health-panel"),
    )
    assert resp.status_code == 200, resp.text
    backup = resp.json()["backup"]
    assert set(backup.keys()) == {
        "enabled",
        "last_success_at",
        "last_age_sec",
        "last_size_bytes",
        "last_integrity",
        "status",
        "retention_kept",
        "note",
    }
    assert backup["enabled"] is False
    assert backup["status"] == "disabled"
    assert backup["last_success_at"] is None
    assert backup["last_age_sec"] is None
    assert backup["last_size_bytes"] is None
    assert backup["last_integrity"] is None
    assert backup["retention_kept"] == 0
    assert backup["note"] == "备份未开启"

    anonymous = client.get("/api/health-panel")
    assert anonymous.status_code == 401
