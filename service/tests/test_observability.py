"""E4 可观测性聚合与告警规则单测（docs/17 §E4）。

覆盖：聚合口径/时间窗口/空数据/权限/脱敏、告警阈值/去重/恢复/静默、
一键重试资格与危险动作禁止。不依赖真机，不伪造时间序列。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect, initialize_database, write_settings
from app.main import create_app
from app.observability import ObservabilityService
from tests.conftest import sign_headers

NOW = int(time.time())


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(data_root=tmp_path / "data", gateway_secret="test-gateway-secret-0123456789")


def _seed_device(
    conn,
    device_id: str = "switch-01",
    status: str = "online",
    last_seen: int = NOW,
    sd_free: int | None = None,
    sd_total: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO devices (device_id, token_hash, token_hint, name, source, created_at, last_seen_at,"
        " status, sd_free, sd_total) VALUES (?, ?, ?, '', 'self', ?, ?, ?, ?, ?)",
        (device_id, "hash", "hint", NOW, last_seen, status, sd_free, sd_total),
    )


def _seed_task(
    conn,
    *,
    device_id: str = "switch-01",
    action: str = "install",
    state: str = "done",
    result_code: int = 0,
    result_msg: str = "",
    created_at: int = NOW,
    retries: int = 0,
) -> None:
    conn.execute(
        "INSERT INTO device_tasks (device_id, action, state, result_code, result_msg, retries,"
        " created_at, updated_at, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}')",
        (device_id, action, state, result_code, result_msg, retries, created_at, NOW),
    )


def _seed_job(
    conn,
    *,
    device_id: str = "switch-01",
    state: str = "done",
    convert_state: str = "done",
    error: str = "",
    convert_error: str = "",
    started_at: int | None = None,
    created_at: int = NOW,
) -> None:
    conn.execute(
        "INSERT INTO device_download_jobs (device_id, torrent_task_id, title, file_name, source_format,"
        " converted_format, convert_state, convert_error, convert_mode, state, error, convert_bytes,"
        " convert_progress, created_at, updated_at, convert_started_at) VALUES (?, 1, 't',"
        " 'f.nsp', 'nsp', 'nsp', ?, ?, 'after_download', ?, ?, 0, 0, ?, ?, ?)",
        (
            device_id,
            convert_state,
            convert_error,
            state,
            error,
            created_at,
            NOW,
            started_at,
        ),
    )


def _seed_snapshot(conn, device_id: str, free: int, total: int, captured_at: int = NOW) -> None:
    conn.execute(
        "INSERT INTO device_storage_snapshots (device_id, captured_at, sd_free, sd_total, sd_mounted, source)"
        " VALUES (?, ?, ?, ?, 1, 'heartbeat')",
        (device_id, captured_at, free, total),
    )


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return _make_settings(tmp_path)


@pytest.fixture()
def client(settings: Settings) -> TestClient:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


# —— 聚合口径 / 空数据 / 时间窗口 ——


def test_metrics_empty_state_returns_null_rates_and_empty_samples(client: TestClient) -> None:
    resp = client.get("/api/devices/metrics", headers=sign_headers(method="GET", path="/api/devices/metrics"))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["tasks"] == {
        "total": 0,
        "done": 0,
        "failed": 0,
        "other": 0,
        "success_rate": None,
        "success_rate_denominator": 0,
        "failure_reasons": [],
    }
    assert body["download_jobs"]["total"] == 0
    assert body["conversion"]["sample_count"] == 0
    assert body["conversion"]["peak_memory_rss"] is None
    assert body["conversion"]["memory_sampling"] == "none"
    assert body["storage"]["points"] == []
    assert body["timeline"] == {"items": [], "total": 0, "limit": 50}


def test_metrics_window_filters_old_tasks_and_device_isolation(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-a")
        _seed_device(conn, "switch-b")
        _seed_task(conn, device_id="switch-a", state="failed", result_msg="timeout", created_at=NOW - 7200)
        _seed_task(conn, device_id="switch-b", state="done", created_at=NOW - 60)
        conn.commit()
    finally:
        conn.close()

    svc = ObservabilityService(settings)
    old_window = svc.metrics(window_hours=1)
    assert old_window["tasks"]["total"] == 1  # 1 小时窗外的失败任务被排除
    assert old_window["tasks"]["done"] == 1
    global_metrics = svc.metrics(window_hours=24)
    assert global_metrics["tasks"]["total"] == 2
    device_only = svc.metrics(device_id="switch-b", window_hours=24)
    assert device_only["tasks"]["total"] == 1
    assert device_only["device_id"] == "switch-b"


def test_metrics_success_rate_denominator_and_failure_reasons(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn)
        _seed_task(conn, state="done", result_msg="install rc=0")
        _seed_task(conn, state="done", result_msg="install rc=0")
        _seed_task(conn, state="failed", result_code=56, result_msg="network reset 断连")
        _seed_task(conn, state="failed", result_msg="permission denied 权限不足")
        conn.commit()
    finally:
        conn.close()

    body = ObservabilityService(settings).metrics()
    tasks = body["tasks"]
    assert tasks["done"] == 2 and tasks["failed"] == 2
    assert tasks["success_rate_denominator"] == 4
    assert tasks["success_rate"] == 0.5
    reasons = {item["reason"]: item["bucket"] for item in tasks["failure_reasons"]}
    assert any(bucket == "retryable_transient" for bucket in reasons.values())
    assert any(bucket == "non_retryable" for bucket in reasons.values())
    assert sorted(reasons.values()) == ["non_retryable", "retryable_transient"]


def test_metrics_conversion_duration_from_timestamps_memory_not_fabricated(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn)
        _seed_job(conn, state="done", started_at=NOW - 120)
        _seed_job(conn, state="done", started_at=NOW - 60)
        _seed_job(conn, state="failed", convert_state="convert_failed", error="hash mismatch")
        conn.commit()
    finally:
        conn.close()

    conv = ObservabilityService(settings).metrics()["conversion"]
    assert conv["sample_count"] == 2
    assert conv["avg_duration_sec"] == 90.0
    assert conv["max_duration_sec"] == 120.0
    assert conv["convert_failed"] == 1
    assert conv["peak_memory_rss"] is None
    assert conv["memory_sampling"] == "none"


def test_metrics_invalid_params_rejected(client: TestClient) -> None:
    bad_window_path = "/api/devices/metrics?window_hours=abc"
    bad_window = client.get(
        bad_window_path,
        headers=sign_headers(method="GET", path=bad_window_path),
    )
    assert bad_window.status_code == 400
    bad_device_path = "/api/devices/metrics?device_id=bad%20id!"
    bad_device = client.get(
        bad_device_path,
        headers=sign_headers(method="GET", path=bad_device_path),
    )
    assert bad_device.status_code == 400


# —— 权限 / 脱敏 ——


def test_readonly_can_read_metrics_but_alert_check_is_write(client: TestClient) -> None:
    readonly_metrics = sign_headers(method="GET", path="/api/devices/metrics", email="readonly@example.com")
    readonly_alerts = sign_headers(method="GET", path="/api/devices/alerts", email="readonly@example.com")
    assert client.get("/api/devices/metrics", headers=readonly_metrics).status_code == 200
    assert client.get("/api/devices/alerts", headers=readonly_alerts).status_code == 200

    check_readonly = client.post(
        "/api/devices/alerts/check",
        headers=sign_headers(method="POST", path="/api/devices/alerts/check", email="readonly@example.com"),
    )
    assert check_readonly.status_code == 403
    check_admin = client.post(
        "/api/devices/alerts/check",
        headers=sign_headers(method="POST", path="/api/devices/alerts/check"),
    )
    assert check_admin.status_code == 200


def test_metrics_response_redacts_url_ip_and_excludes_ticket_fields(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn)
        _seed_task(
            conn,
            state="failed",
            result_msg="download from https://box.adep.top/s/secret-token/x.nsp failed at 10.0.99.229",
        )
        conn.commit()
    finally:
        conn.close()

    body = ObservabilityService(settings).metrics()
    raw = repr(body)
    assert "secret-token" not in raw
    assert "10.0.99.229" not in raw
    for reason in body["tasks"]["failure_reasons"]:
        assert "https://" not in reason["reason"]
        assert "ticket" not in reason["reason"].lower()
    # 聚合响应不携带票据/命令/URL 敏感字段
    def _walk(node: Any) -> set[str]:
        if isinstance(node, dict):
            return set(node.keys()) | {k for v in node.values() for k in _walk(v)}
        if isinstance(node, list):
            return {k for v in node for k in _walk(v)}
        return set()

    keys = _walk(body)
    assert not {"nsp_url", "command", "ticket_hash", "ticket"} & keys


# —— 告警规则 / 去重 / 恢复 / 静默 ——


def test_alert_rules_offline_storage_consecutive_failures(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-offline", status="offline", last_seen=NOW - 300)
        _seed_device(conn, "switch-full", status="online")
        _seed_snapshot(conn, "switch-full", free=100 * 1024 * 1024, total=32 * 1024**3)
        for _ in range(3):
            _seed_task(conn, device_id="switch-full", state="failed", result_msg="nomem 内存不足")
        conn.commit()
    finally:
        conn.close()

    svc = ObservabilityService(settings)
    result = svc.evaluate_alerts()
    active = result["active"]
    assert "offline:switch-offline" in active
    assert "storage_low:switch-full" in active
    assert "consecutive_failures:switch-full" in active
    assert result["active_count"] == 3
    # 离线事件级别不低于 warning
    assert active["offline:switch-offline"]["level"] in ("warning", "critical")


def test_alert_dedup_then_resolve_when_condition_clears(settings: Settings, monkeypatch) -> None:
    from app import observability as obs_mod

    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-01", status="offline", last_seen=NOW - 300)
        conn.commit()
    finally:
        conn.close()

    svc = ObservabilityService(settings)
    first = svc.evaluate_alerts()
    assert first["active_count"] == 1
    # 告警触发事件落 device_events（无通知配置也留记录）
    conn = connect(settings.db_path)
    try:
        ev_count = conn.execute(
            "SELECT COUNT(*) AS c FROM device_events WHERE event_type = 'device_alert'"
        ).fetchone()["c"]
    finally:
        conn.close()
    assert ev_count == 1
    second = svc.evaluate_alerts()
    # 同条件在冷却窗口内不重复外发
    assert second["events"] == []
    assert second["active_count"] == 1

    # 设备回到在线 → 告警恢复
    conn = connect(settings.db_path)
    try:
        conn.execute("UPDATE devices SET status = 'online', last_seen_at = ? WHERE device_id = ?", (NOW, "switch-01"))
        conn.commit()
    finally:
        conn.close()
    # 冷却窗口内的恢复事件静默（避免设备心跳抖动反复 offline/online 刷屏）
    in_cooldown = svc.evaluate_alerts()
    assert in_cooldown["active_count"] == 0
    assert in_cooldown["events"] == []

    # 设备重新离线再恢复：冷却内不重复告警；冷却到期后恢复正常发出 resolved
    conn = connect(settings.db_path)
    try:
        conn.execute("UPDATE devices SET status = 'offline', last_seen_at = ? WHERE device_id = ?", (NOW - 300, "switch-01"))
        conn.commit()
    finally:
        conn.close()
    clock = {"v": NOW + 31 * 60}
    monkeypatch.setattr(obs_mod, "_now", lambda: clock["v"])
    again = svc.evaluate_alerts()
    assert again["active_count"] == 1
    assert again["events"] and again["events"][0]["transition"] == "triggered"

    clock["v"] += 31 * 60
    conn = connect(settings.db_path)
    try:
        conn.execute("UPDATE devices SET status = 'online', last_seen_at = ? WHERE device_id = ?", (clock["v"], "switch-01"))
        conn.commit()
    finally:
        conn.close()
    third = svc.evaluate_alerts()
    assert third["active_count"] == 0
    assert any(event["transition"] == "resolved" for event in third["events"])


def test_alert_silenced_and_disabled_delivery(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-01", status="offline", last_seen=NOW - 300)
        write_settings(conn, {"alert.device_silenced": ["offline:switch-01"]})
        conn.commit()
    finally:
        conn.close()

    svc = ObservabilityService(settings)
    silenced = svc.evaluate_alerts()
    assert silenced["events"][0]["delivery"] == "skipped"
    assert silenced["active"]["offline:switch-01"]["silenced"] is True

    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"alert.device_enabled": False, "device_alert.state": {}})
        conn.commit()
    finally:
        conn.close()
    disabled = svc.evaluate_alerts()
    # 总开关关闭：不推送，激活项保留，事件投递标记 disabled
    assert disabled["enabled"] is False
    assert disabled["active_count"] == 1
    assert disabled["events"][0]["delivery"] == "disabled"


def test_storage_threshold_zero_disables_rule(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-full", status="online")
        _seed_snapshot(conn, "switch-full", free=0, total=32 * 1024**3)
        write_settings(conn, {"alert.device_storage_free_mb": 0})
        conn.commit()
    finally:
        conn.close()

    result = ObservabilityService(settings).evaluate_alerts()
    assert not any(key.startswith("storage_low:") for key in result["active"])


def test_conversion_failure_rate_needs_min_samples(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-01")
        # 样本不足（2 < 默认 min_samples=3）不触发失败率告警
        _seed_job(conn, state="failed", convert_state="convert_failed", error="hash mismatch")
        _seed_job(conn, state="failed", convert_state="convert_failed", error="hash mismatch")
        conn.commit()
    finally:
        conn.close()

    svc = ObservabilityService(settings)
    assert not any(key.startswith("convert_fail_rate:") for key in svc.evaluate_alerts()["active"])

    conn = connect(settings.db_path)
    try:
        _seed_job(conn, state="failed", convert_state="convert_failed", error="hash mismatch")
        conn.commit()
    finally:
        conn.close()
    result = svc.evaluate_alerts()
    assert "convert_fail_rate:switch-01" in result["active"]


# —— 一键重试资格与危险动作禁止 ——


def test_deterministic_failure_not_retryable_and_danger_actions_excluded(client: TestClient) -> None:
    reg = client.post("/api/devices/register", json={"device_id": "switch-01", "firmware": "v44"}).json()
    token = reg["token"]
    path = "/api/devices/switch-01/dispatch"
    resp = client.post(
        path,
        json={"action": "install", "nsp_url": "https://box.adep.top/s/x/n.nsp"},
        headers=sign_headers(method="POST", path=path),
    )
    assert resp.status_code == 201
    task_id = resp.json()["task"]["id"]

    # 设备上报确定性失败（权限不足）
    client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={"state": "failed", "result_code": 403, "result_msg": "permission denied 权限不足"},
        headers={"X-Device-Token": token},
    )

    retry_path = f"/api/devices/switch-01/tasks/{task_id}/retry"
    retry = client.post(
        retry_path,
        json={"confirmed": True},
        headers=sign_headers(method="POST", path=retry_path),
    )
    assert retry.status_code == 400
    assert retry.json()["error"]["code"] == "TSB_TASK_NOT_RETRYABLE"

    # 危险动作（reboot/shutdown/uninstall/exit/delete/move）不在可重试白名单内
    from app.retry_policy import DEFAULT_RETRYABLE_ACTIONS

    for danger in ("reboot", "shutdown", "app_uninstall", "app_exit", "fs_delete", "fs_move"):
        assert danger not in DEFAULT_RETRYABLE_ACTIONS


def test_non_failed_task_retry_rejected(client: TestClient) -> None:
    client.post("/api/devices/register", json={"device_id": "switch-02"})
    path = "/api/devices/switch-02/dispatch"
    resp = client.post(
        path,
        json={"action": "note", "params": {"note": "hi"}},
        headers=sign_headers(method="POST", path=path),
    )
    task_id = resp.json()["task"]["id"]
    retry_path = f"/api/devices/switch-02/tasks/{task_id}/retry"
    retry = client.post(
        retry_path,
        json={"confirmed": True},
        headers=sign_headers(method="POST", path=retry_path),
    )
    assert retry.status_code == 400
    assert retry.json()["error"]["code"] == "TSB_INVALID_REQUEST"


def test_alert_notifier_not_duplicated_and_offline_not_respammed(tmp_path: Path, monkeypatch) -> None:
    """回归：走 NotificationService 时只落一条 device_alert，离线倒计时变化不重复触发/外发。"""
    from app import observability as obs_mod
    from app.notifications import NotificationService

    settings = Settings(
        data_root=tmp_path / "data",
        gateway_secret="test-gateway-secret-0123456789",
        feishu_webhook="https://example.invalid/hook",
    )
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-01", status="offline", last_seen=NOW - 300)
        conn.commit()
    finally:
        conn.close()

    sent: list[dict[str, Any]] = []
    notifier = NotificationService(settings, sender=lambda url, payload: sent.append(payload))
    svc = ObservabilityService(settings, notifier=notifier)

    clock = {"v": NOW}
    monkeypatch.setattr(obs_mod, "_now", lambda: clock["v"])
    first = svc.evaluate_alerts()
    assert first["events"][0]["transition"] == "triggered"
    assert first["events"][0]["delivery"] == "sent"

    # 之后每 5 秒一轮、心跳超时秒数持续变化，也不应产生新事件或再次外发
    for step in range(1, 4):
        clock["v"] = NOW + step * 5
        nxt = svc.evaluate_alerts()
        assert nxt["events"] == []
    assert len(sent) == 1

    conn = connect(settings.db_path)
    try:
        rows = conn.execute(
            "SELECT message, delivery FROM device_events WHERE event_type = 'device_alert'"
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    assert rows[0]["message"] == "设备离线（心跳超时）"
    assert rows[0]["delivery"] == "sent"


def test_alert_flapping_suppressed_within_cooldown(settings: Settings, monkeypatch) -> None:
    """设备心跳抖动在冷却窗口内反复 offline/online，不应重复产生告警/恢复事件。"""
    from app import observability as obs_mod

    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-01", status="offline", last_seen=NOW - 300)
        conn.commit()
    finally:
        conn.close()

    clock = {"v": NOW}
    monkeypatch.setattr(obs_mod, "_now", lambda: clock["v"])
    svc = ObservabilityService(settings)
    first = svc.evaluate_alerts()
    assert [e["transition"] for e in first["events"]] == ["triggered"]

    for i in range(1, 5):
        clock["v"] = NOW + i * 60
        conn = connect(settings.db_path)
        try:
            status = "online" if i % 2 else "offline"
            last_seen = clock["v"] if status == "online" else NOW - 300
            conn.execute("UPDATE devices SET status = ?, last_seen_at = ? WHERE device_id = ?", (status, last_seen, "switch-01"))
            conn.commit()
        finally:
            conn.close()
        assert svc.evaluate_alerts()["events"] == []
