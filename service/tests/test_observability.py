"""E4 可观测性聚合与告警规则单测（docs/17 §E4）。

覆盖：聚合口径/时间窗口/空数据/权限/脱敏、告警阈值/去重/恢复/静默、
一键重试资格与危险动作禁止。不依赖真机，不伪造时间序列。
"""

from __future__ import annotations

import datetime as _dt
import json
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect, initialize_database, write_settings
from app.devices import DeviceService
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
def client(settings: Settings) -> Iterator[TestClient]:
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
    """去重/冷却/恢复状态机。

    全程注入可控时钟：触发时间戳与冷却比较都走同一时钟，不依赖真实 `time.time()`，
    避免模块导入到首轮评估之间的墙钟漂移吃掉 360 分钟离线冷却的 1 分钟余量（既有 flake 回归）。
    """
    from app import observability as obs_mod

    clock = {"v": 1_700_000_000}
    monkeypatch.setattr(obs_mod, "_now", lambda: clock["v"])

    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-01", status="offline", last_seen=clock["v"] - 300)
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
        conn.execute("UPDATE devices SET status = 'online', last_seen_at = ? WHERE device_id = ?", (clock["v"], "switch-01"))
        conn.commit()
    finally:
        conn.close()
    # 冷却窗口内的恢复事件静默（避免设备心跳抖动反复 offline/online 刷屏）
    in_cooldown = svc.evaluate_alerts()
    assert in_cooldown["active_count"] == 0
    assert in_cooldown["events"] == []

    # 设备重新离线：跨过 360 分钟离线冷却后再次 triggered
    conn = connect(settings.db_path)
    try:
        conn.execute("UPDATE devices SET status = 'offline', last_seen_at = ? WHERE device_id = ?", (clock["v"] - 300, "switch-01"))
        conn.commit()
    finally:
        conn.close()
    clock["v"] += 361 * 60
    again = svc.evaluate_alerts()
    assert again["active_count"] == 1
    assert again["events"] and again["events"][0]["transition"] == "triggered"

    # 再次跨过冷却窗口后恢复，发出 resolved
    clock["v"] += 361 * 60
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

    sent: list[Mapping[str, Any]] = []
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


# —— D42 其余规则触发样本 / 恢复 / 阈值概览 ——


def test_alert_crash_and_convert_duration_slow_rules_trigger(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-01")
        conn.execute(
            "INSERT INTO device_events (device_id, event_type, level, message, detail, delivery, created_at)"
            " VALUES (?, 'device_crash', 'critical', '设备崩溃事件', ?, 'sent', ?)",
            (
                "switch-01",
                json.dumps({"error_code": "2168-0002", "program_id": "010000000000dba2"}),
                NOW,
            ),
        )
        # 两条长耗时完成 job：平均耗时高于默认 1800s 阈值，样本数满足 min_samples=3 前不触发；
        # 这里补到 3 条，验证 convert_duration_slow 规则。
        for _ in range(3):
            _seed_job(conn, state="done", started_at=NOW - 2000)
        conn.commit()
    finally:
        conn.close()

    active = ObservabilityService(settings).evaluate_alerts()["active"]
    assert any(key.startswith("crash:switch-01:") for key in active)
    assert "convert_duration_slow:switch-01" in active


def test_alert_resolved_event_emitted_after_condition_clears(settings: Settings, monkeypatch) -> None:
    """离线触发 → 条件消除（冷却到期）→ 发出 resolved 事件，激活项清空。"""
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

    # 设备恢复在线，跨过离线长冷却窗口（默认 360 分钟）后本轮评估应产出 resolved
    clock["v"] = NOW + 361 * 60
    conn = connect(settings.db_path)
    try:
        conn.execute("UPDATE devices SET status = 'online', last_seen_at = ? WHERE device_id = ?", (clock["v"], "switch-01"))
        conn.commit()
    finally:
        conn.close()
    resolved = svc.evaluate_alerts()
    assert resolved["active_count"] == 0
    resolved_events = [event for event in resolved["events"] if event["transition"] == "resolved"]
    assert resolved_events
    assert resolved_events[0]["message"] == "设备恢复在线（心跳恢复）"


def test_offline_alert_reminder_respects_long_offline_cooldown(settings: Settings, monkeypatch) -> None:
    """离线告警触发后 60 分钟不重复提醒；默认冷却 360 分钟到期后才发 reminder。"""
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
    assert [e["transition"] for e in svc.evaluate_alerts()["events"]] == ["triggered"]

    # 原 30 分钟冷却不再触发离线提醒
    clock["v"] = NOW + 60 * 60
    assert svc.evaluate_alerts()["events"] == []

    # 跨过默认 360 分钟离线冷却后发出 reminder
    clock["v"] = NOW + 361 * 60
    reminder = svc.evaluate_alerts()
    assert [e["transition"] for e in reminder["events"]] == ["reminder"]


def test_alerts_status_exposes_thresholds_and_sample_summary(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-01")
        _seed_task(conn, state="done")
        _seed_job(conn, state="done", started_at=NOW - 60)
        _seed_snapshot(conn, "switch-01", free=100 * 1024 * 1024, total=32 * 1024**3)
        conn.commit()
    finally:
        conn.close()

    status = ObservabilityService(settings).alerts_status()
    thresholds = status["thresholds"]
    assert thresholds["offline_after_sec"] == 90
    assert thresholds["min_samples"] == 3
    assert thresholds["cooldown_minutes"] == 30
    summary = status["sample_summary"]
    assert summary["devices"] == 1
    assert summary["recent_tasks"] == 1
    assert summary["recent_jobs"] == 1
    assert summary["storage_snapshots"] == 1


# —— D43 转换峰值内存采样 ——


def test_conversion_peak_memory_aggregates_only_sampled_rss(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn)
        # 迁移 026 之后真实采样落库的 job
        _seed_job(conn, state="done", started_at=NOW - 120)
        conn.execute(
            "UPDATE device_download_jobs SET peak_memory_rss = ?, memory_sampled_at = ? WHERE id = ?",
            (4 * 1024**2, NOW, conn.execute("SELECT id FROM device_download_jobs ORDER BY id DESC LIMIT 1").fetchone()["id"]),
        )
        # 历史空窗 job：无采样点，保持 NULL 不回填
        _seed_job(conn, state="done", started_at=NOW - 60)
        conn.commit()
    finally:
        conn.close()

    conv = ObservabilityService(settings).metrics()["conversion"]
    assert conv["sample_count"] == 2
    assert conv["peak_memory_rss"] == 4 * 1024**2
    assert conv["memory_sampling"] == "rss"


def test_conversion_memory_unsampled_history_stays_null(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn)
        _seed_job(conn, state="done", started_at=NOW - 60)
        conn.commit()
    finally:
        conn.close()

    conv = ObservabilityService(settings).metrics()["conversion"]
    assert conv["peak_memory_rss"] is None
    assert conv["memory_sampling"] == "none"


# —— D44 传输秒级轻量快照 ——


def _seed_transfer(
    conn,
    *,
    device_id: str = "switch-01",
    direction: str = "upload",
    created_at: int = NOW - 10,
) -> int:
    conn.execute(
        "INSERT INTO device_transfers (device_id, direction, ticket_hash, device_path, file_name,"
        " size, progress, sha256, state, error, created_by, staged_path, created_at, updated_at, expires_at)"
        " VALUES (?, ?, 'hash', '/switch/agent/x.nsp', 'x.nsp', ?, 0, '', 'downloading', '', '', '', ?, ?, ?)",
        (device_id, direction, 100_000, created_at, NOW, NOW + 7200),
    )
    return int(conn.execute("SELECT id FROM device_transfers ORDER BY id DESC LIMIT 1").fetchone()["id"])


def test_transfer_samples_expose_instantaneous_rate(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn)
        transfer_id = _seed_transfer(conn)
        # 相邻两点：5s 内推进 20_000 B → 瞬时速率 4000 B/s
        conn.execute(
            "INSERT INTO device_transfer_samples (transfer_id, captured_at, bytes) VALUES (?, ?, ?), (?, ?, ?)",
            (transfer_id, NOW - 5, 10_000, transfer_id, NOW, 30_000),
        )
        conn.commit()
    finally:
        conn.close()

    transfers = ObservabilityService(settings).metrics()["transfers"]
    assert len(transfers["samples"]) == 1
    bucket = transfers["samples"][0]
    assert bucket["transfer_id"] == transfer_id
    assert bucket["points"][0]["rate_bps"] is None
    assert bucket["points"][1]["rate_bps"] == 4000.0


def test_transfer_samples_empty_when_unsampled(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn)
        _seed_transfer(conn)
        conn.commit()
    finally:
        conn.close()

    transfers = ObservabilityService(settings).metrics()["transfers"]
    assert transfers["samples"] == []


# —— D45 存储快照日聚合归档 ——


def test_storage_snapshot_rollup_archives_old_points(settings: Settings) -> None:
    initialize_database(settings)
    # 固定基准时刻：两张快照落在同一个 UTC 日（正午前后 30 分钟），`now` 也取固定基准，
    # 不依赖真实墙钟/UTC 日界——避免两点跨午夜被日分组拆到两行导致 point_count=1≠2（既有 flake 回归）。
    base_day = _dt.datetime(2023, 11, 15, 12, 0, 0, tzinfo=_dt.UTC)
    old_a = int(base_day.timestamp())
    old_b = old_a + 1800
    now = int((base_day + _dt.timedelta(days=31)).timestamp())
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-01")
        conn.execute(
            "INSERT INTO device_storage_snapshots (device_id, captured_at, sd_free, sd_total, sd_mounted, source)"
            " VALUES (?, ?, ?, ?, 1, 'heartbeat'), (?, ?, ?, ?, 1, 'heartbeat')",
            (
                "switch-01", old_a, 100 * 1024**2, 32 * 1024**3,
                "switch-01", old_b, 120 * 1024**2, 32 * 1024**3,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    devices = DeviceService(settings)
    conn = connect(settings.db_path)
    try:
        rolled = devices._rollup_storage_snapshots(conn, now)
        conn.commit()
        assert rolled == 2
        daily = conn.execute(
            "SELECT free_min, free_avg, free_max, point_count FROM device_storage_daily WHERE device_id = ?",
            ("switch-01",),
        ).fetchone()
        assert daily["point_count"] == 2
        assert daily["free_min"] == 100 * 1024**2
        assert daily["free_max"] == 120 * 1024**2
        assert daily["free_avg"] == 110 * 1024**2
        remaining = conn.execute(
            "SELECT COUNT(*) AS c FROM device_storage_snapshots WHERE device_id = ?", ("switch-01",)
        ).fetchone()["c"]
        assert remaining == 0
    finally:
        conn.close()

    storage = ObservabilityService(settings).metrics()["storage"]
    assert storage["sample_count"] == 0
    assert len(storage["daily"]) == 1


# —— D46 管理员重试链路：成功重派 / 确定性失败拒绝 / 危险动作禁止 ——


def _dispatch(client: TestClient, device_id: str, action: str, *, confirmed: bool = False) -> int:
    path = f"/api/devices/{device_id}/dispatch"
    resp = client.post(
        path,
        json={"action": action, "nsp_url": "https://box.adep.top/s/x/n.nsp", "confirmed": confirmed},
        headers=sign_headers(method="POST", path=path),
    )
    assert resp.status_code == 201, resp.text
    return int(resp.json()["task"]["id"])


def test_retry_successfully_requeues_retryable_transient_task(client: TestClient) -> None:
    reg = client.post("/api/devices/register", json={"device_id": "switch-retry", "firmware": "v44"}).json()
    token = reg["token"]
    task_id = _dispatch(client, "switch-retry", "install")
    client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={"state": "failed", "result_code": 56, "result_msg": "http 206 rc=56 接收错误"},
        headers={"X-Device-Token": token},
    )

    retry_path = f"/api/devices/switch-retry/tasks/{task_id}/retry"
    retry = client.post(
        retry_path,
        json={"confirmed": True},
        headers=sign_headers(method="POST", path=retry_path),
    )
    assert retry.status_code == 200, retry.text
    task = retry.json()["task"]
    assert task["state"] == "dispatched"
    assert task["retries"] == 1

    # 缺二次确认门禁不放行
    denied = client.post(
        retry_path,
        json={"confirmed": False},
        headers=sign_headers(method="POST", path=retry_path),
    )
    assert denied.status_code == 400
    assert denied.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"


def test_retry_rejects_danger_action_even_if_transient(client: TestClient) -> None:
    reg = client.post("/api/devices/register", json={"device_id": "switch-danger"}).json()
    token = reg["token"]
    task_id = _dispatch(client, "switch-danger", "reboot", confirmed=True)
    client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={"state": "failed", "result_code": 28, "result_msg": "timeout 超时"},
        headers={"X-Device-Token": token},
    )

    retry_path = f"/api/devices/switch-danger/tasks/{task_id}/retry"
    retry = client.post(
        retry_path,
        json={"confirmed": True},
        headers=sign_headers(method="POST", path=retry_path),
    )
    assert retry.status_code == 400
    assert retry.json()["error"]["code"] == "TSB_ACTION_NOT_RETRYABLE"


# —— M1 通道健康告警：去重（6h 冷却）与恢复通知 ——


def _seed_channel_gap_task(conn, *, device_id: str, created_at: int, gap: int, action: str = "app_list") -> None:
    conn.execute(
        "INSERT INTO device_tasks (device_id, action, state, result_code, result_msg, retries,"
        " created_at, updated_at, reported_at, detail, picked_at, poll_gap_sec)"
        " VALUES (?, ?, 'done', 0, '', 0, ?, ?, ?, '{}', ?, ?)",
        (device_id, action, created_at, created_at + 2, created_at + 2, created_at + 2, gap),
    )


def test_channel_health_suspect_alert_dedup_and_recovery(settings: Settings, monkeypatch) -> None:
    from app import observability as obs_mod

    clock = {"v": 1_800_000_000}
    monkeypatch.setattr(obs_mod, "_now", lambda: clock["v"])

    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-suspect", status="online", last_seen=clock["v"] - 5)
        for gap in (120, 130, 140):
            _seed_channel_gap_task(conn, device_id="switch-suspect", created_at=clock["v"] - 300, gap=gap)
        conn.commit()
    finally:
        conn.close()

    svc = ObservabilityService(settings)
    first = svc.evaluate_alerts()
    key = "channel_health:switch-suspect:suspect"
    assert key in first["active"]
    assert first["active"][key]["type"] == "channel_suspect"
    events = [e for e in first["events"] if e["key"] == key]
    assert events and events[0]["transition"] == "triggered"

    def _beat() -> None:
        conn = connect(settings.db_path)
        try:
            conn.execute(
                "UPDATE devices SET status = 'online', last_seen_at = ? WHERE device_id = 'switch-suspect'",
                (clock["v"] - 5,),
            )
            conn.commit()
        finally:
            conn.close()

    # 冷却期（默认 360 分钟）内：条件仍在（设备心跳照常）也不重复外发
    clock["v"] += 600
    _beat()
    second = svc.evaluate_alerts()
    assert key in second["active"]
    assert [e for e in second["events"] if e["key"] == key] == []

    # 过了冷却：条件仍在（新任务把窗口内的超预算样本补齐）→ 补一条 reminder
    clock["v"] += 360 * 60
    _beat()
    conn = connect(settings.db_path)
    try:
        conn.execute("DELETE FROM device_tasks WHERE device_id = 'switch-suspect'")
        for gap in (120, 130, 140):
            _seed_channel_gap_task(conn, device_id="switch-suspect", created_at=clock["v"] - 300, gap=gap)
        conn.commit()
    finally:
        conn.close()
    third = svc.evaluate_alerts()
    reminders = [e for e in third["events"] if e["key"] == key]
    assert reminders and reminders[0]["transition"] == "reminder"

    # 条件恢复：发出 resolved（同样受冷却约束，先过冷却窗口），文案为通道恢复，且 active 清空
    clock["v"] += 360 * 60
    _beat()
    conn = connect(settings.db_path)
    try:
        conn.execute("DELETE FROM device_tasks WHERE device_id = 'switch-suspect'")
        _seed_channel_gap_task(conn, device_id="switch-suspect", created_at=clock["v"] - 60, gap=4)
        # 设备醒来：心跳恢复新鲜（否则按心跳过期仍保守判 suspect）
        conn.execute(
            "UPDATE devices SET status = 'online', last_seen_at = ? WHERE device_id = 'switch-suspect'",
            (clock["v"] - 5,),
        )
        conn.commit()
    finally:
        conn.close()
    clock["v"] += 60
    resolved = svc.evaluate_alerts()
    assert key not in resolved["active"]
    resolved_events = [e for e in resolved["events"] if e["key"] == key]
    assert resolved_events and resolved_events[0]["transition"] == "resolved"
    assert "通道恢复" in resolved_events[0]["message"]


def test_channel_health_backlog_alert_and_no_alert_when_disabled(settings: Settings, monkeypatch) -> None:
    from app import observability as obs_mod

    clock = {"v": 1_800_100_000}
    monkeypatch.setattr(obs_mod, "_now", lambda: clock["v"])

    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-backlog", status="online", last_seen=clock["v"] - 3)
        for offset in (400, 360, 320):
            conn.execute(
                "INSERT INTO device_tasks (device_id, action, state, result_code, result_msg, retries,"
                " created_at, updated_at, reported_at, detail, picked_at, poll_gap_sec)"
                " VALUES ('switch-backlog', 'app_list', 'done', 0, '', 0, ?, ?, ?, '{}', ?, 4)",
                (clock["v"] - offset, clock["v"] - offset + 2, clock["v"] - offset + 120, clock["v"] - offset + 2),
            )
        conn.commit()
    finally:
        conn.close()

    svc = ObservabilityService(settings)
    result = svc.evaluate_alerts()
    key = "channel_health:switch-backlog:backlog"
    assert key in result["active"]
    assert result["active"][key]["type"] == "channel_backlog"

    # 关闭通道告警开关后不再产生该类 active（既有规则不受影响）
    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"channel.alert_enabled": False, "device_alert.state": {}})
        conn.commit()
    finally:
        conn.close()
    disabled = svc.evaluate_alerts()
    assert key not in disabled["active"]


# —— N1 设备时钟偏差告警：仅 warn 触发、去重（12h 冷却）、恢复 ——


def _seed_clock_offset_task(conn, *, device_id: str, created_at: int, offset: float) -> None:
    conn.execute(
        "INSERT INTO device_tasks (device_id, action, state, result_code, result_msg, retries,"
        " created_at, updated_at, reported_at, detail, clock_offset_sec)"
        " VALUES (?, 'power_info', 'done', 0, '', 0, ?, ?, ?, '{}', ?)",
        (device_id, created_at, created_at + 2, created_at + 2, offset),
    )


def test_clock_skew_alert_only_on_warn_with_denoise_and_recovery(settings: Settings, monkeypatch) -> None:
    from app import observability as obs_mod

    clock = {"v": 1_800_200_000}
    monkeypatch.setattr(obs_mod, "_now", lambda: clock["v"])

    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-clock", status="online", last_seen=clock["v"] - 5)
        # notice 级（+16s，真机实测值）：只展示不动告警
        for _ in range(3):
            _seed_clock_offset_task(conn, device_id="switch-clock", created_at=clock["v"] - 300, offset=16.0)
        conn.commit()
    finally:
        conn.close()

    svc = ObservabilityService(settings)
    key = "device_clock_skew:switch-clock"
    notice = svc.evaluate_alerts()
    assert key not in notice["active"]
    assert [e for e in notice["events"] if e["key"] == key] == []

    # warn 级但只有 1 个样本：不告警（要求最近 ≥2 样本）
    conn = connect(settings.db_path)
    try:
        conn.execute("DELETE FROM device_tasks WHERE device_id = 'switch-clock'")
        _seed_clock_offset_task(conn, device_id="switch-clock", created_at=clock["v"] - 300, offset=300.0)
        conn.commit()
    finally:
        conn.close()
    single = svc.evaluate_alerts()
    assert key not in single["active"]

    # warn 级 + 2 样本 → triggered
    conn = connect(settings.db_path)
    try:
        conn.execute("DELETE FROM device_tasks WHERE device_id = 'switch-clock'")
        for _ in range(2):
            _seed_clock_offset_task(conn, device_id="switch-clock", created_at=clock["v"] - 300, offset=300.0)
        conn.commit()
    finally:
        conn.close()
    first = svc.evaluate_alerts()
    assert key in first["active"]
    assert first["active"][key]["type"] == "device_clock_skew"
    events = [e for e in first["events"] if e["key"] == key]
    assert events and events[0]["transition"] == "triggered"
    assert "快" in events[0]["message"]

    # 冷却期（默认 720 分钟）：条件仍在也不重复外发
    clock["v"] += 600
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE devices SET status = 'online', last_seen_at = ? WHERE device_id = 'switch-clock'",
            (clock["v"] - 5,),
        )
        conn.commit()
    finally:
        conn.close()
    second = svc.evaluate_alerts()
    assert key in second["active"]
    assert [e for e in second["events"] if e["key"] == key] == []

    # 过冷却（12h）：样本仍在 24h 窗口内 → reminder
    clock["v"] += 720 * 60
    conn = connect(settings.db_path)
    try:
        conn.execute("DELETE FROM device_tasks WHERE device_id = 'switch-clock'")
        for _ in range(2):
            _seed_clock_offset_task(conn, device_id="switch-clock", created_at=clock["v"] - 300, offset=300.0)
        conn.commit()
    finally:
        conn.close()
    third = svc.evaluate_alerts()
    reminders = [e for e in third["events"] if e["key"] == key]
    assert reminders and reminders[0]["transition"] == "reminder"

    # 恢复：新样本回到阈值内（过冷却后）→ resolved 文案为时钟恢复，active 清空
    clock["v"] += 720 * 60
    conn = connect(settings.db_path)
    try:
        conn.execute("DELETE FROM device_tasks WHERE device_id = 'switch-clock'")
        for _ in range(2):
            _seed_clock_offset_task(conn, device_id="switch-clock", created_at=clock["v"] - 300, offset=2.0)
        conn.commit()
    finally:
        conn.close()
    resolved = svc.evaluate_alerts()
    assert key not in resolved["active"]
    resolved_events = [e for e in resolved["events"] if e["key"] == key]
    assert resolved_events and resolved_events[0]["transition"] == "resolved"
    assert "时钟偏差恢复" in resolved_events[0]["message"]


def test_clock_skew_alert_respects_settings_threshold_and_switch(settings: Settings, monkeypatch) -> None:
    from app import observability as obs_mod

    clock = {"v": 1_800_300_000}
    monkeypatch.setattr(obs_mod, "_now", lambda: clock["v"])

    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        _seed_device(conn, "switch-clock2", status="online", last_seen=clock["v"] - 5)
        for _ in range(2):
            _seed_clock_offset_task(conn, device_id="switch-clock2", created_at=clock["v"] - 300, offset=16.0)
        # 把 warn 阈值调到 10s：+16s 从 notice 变 warn → 应告警
        write_settings(conn, {"clock.warn_sec": 10})
        conn.commit()
    finally:
        conn.close()

    svc = ObservabilityService(settings)
    key = "device_clock_skew:switch-clock2"
    tuned = svc.evaluate_alerts()
    assert key in tuned["active"]

    # 关掉开关后不再 active（但激活项保留逻辑由 evaluate 统一维护）
    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"clock.alert_enabled": False})
        conn.commit()
    finally:
        conn.close()
    clock["v"] += 720 * 60 + 60
    off = svc.evaluate_alerts()
    assert key not in off["active"]
