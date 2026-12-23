"""D4 通知与自动化规则测试。

Webhook 地址一律用示例占位 `https://example.invalid/...`；测试不读取、不打印真实凭据。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect, initialize_database, write_settings
from app.devices import DeviceService
from app.notifications import NotificationService
from tests.conftest import sign_headers

PLACEHOLDER_WEBHOOK = "https://example.invalid/webhook-test"


def _signed(method: str, path: str, **extra: str) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers.update(extra)
    return headers


def _register(client: TestClient, device_id: str = "switch-d4") -> dict[str, Any]:
    resp = client.post(
        "/api/devices/register",
        json={"device_id": device_id, "hostname": "emu-switch", "firmware": "v37"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _write(settings: Settings, values: dict[str, Any]) -> None:
    conn = connect(settings.db_path)
    try:
        write_settings(conn, values)
    finally:
        conn.close()


def test_notify_sent_deduped_rate_limited_and_failure_swallowed(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path / "data", gateway_secret="secret", feishu_webhook=PLACEHOLDER_WEBHOOK)
    initialize_database(settings)
    sent: list[Any] = []

    def sender(url: str, payload: Any) -> None:
        sent.append((url, dict(payload)))

    notifier = NotificationService(settings, sender=sender)

    # 首次发送成功
    first = notifier.notify(
        device_id="switch-d4",
        event_type="install_done",
        message="任务完成：2048（#1）",
        detail={"task_id": 1},
        dedup_key="install_done:1",
    )
    assert first["delivery"] == "sent"
    assert len(sent) == 1
    # 事件落库，不携带 Webhook 地址
    conn = connect(settings.db_path)
    try:
        row = conn.execute("SELECT * FROM device_events WHERE id = ?", (first["id"],)).fetchone()
        assert row["delivery"] == "sent"
        assert "example.invalid" not in row["message"]
    finally:
        conn.close()

    # 同去重窗口内重复事件 → 去重，不再外发
    second = notifier.notify(
        device_id="switch-d4",
        event_type="install_done",
        message="任务完成：2048（#1）",
        dedup_key="install_done:1",
    )
    assert second["delivery"] == "deduped"
    assert len(sent) == 1

    # 限流：把每分钟上限压到 1，下一条被限流
    _write(settings, {"notify.rate_limit_per_minute": 1})
    third = notifier.notify(
        device_id="switch-d4",
        event_type="device_online",
        message="设备上线",
        dedup_key="device_online:switch-d4",
    )
    assert third["delivery"] == "rate_limited"
    assert len(sent) == 1

    # 发送异常被吞掉：事件记 failed，不向调用方抛出
    def broken(_url: str, _payload: Any) -> None:
        raise RuntimeError("network down")

    broken_notifier = NotificationService(settings, sender=broken)
    failed = broken_notifier.notify(
        device_id="switch-d4",
        event_type="install_failed",
        message="任务失败：2048（#2）",
        dedup_key="install_failed:2",
    )
    assert failed["delivery"] == "failed"
    assert "network down" in failed["message"]


def test_offline_notify_uses_long_cooldown_across_maintenance_and_alert(tmp_path: Path, monkeypatch) -> None:
    """离线通知（device_offline / 离线 device_alert）共享去重键与长冷却，默认 6 小时内只推一次。"""
    from app import notifications as notify_mod

    settings = Settings(data_root=tmp_path / "data", gateway_secret="secret", feishu_webhook=PLACEHOLDER_WEBHOOK)
    initialize_database(settings)
    sent: list[Any] = []
    notifier = NotificationService(settings, sender=lambda url, payload: sent.append((url, dict(payload))))

    clock = {"v": int(time.time())}
    monkeypatch.setattr(notify_mod, "_now", lambda: clock["v"])

    first = notifier.notify(
        device_id="switch-d4",
        event_type="device_offline",
        level="warning",
        message="设备离线（心跳超时）",
        detail={"machine_state": "idle"},
        dedup_key="offline:switch-d4",
    )
    assert first["delivery"] == "sent"
    assert len(sent) == 1

    # 同去重键的离线告警紧接着到达：被长冷却去重
    alert = notifier.notify(
        device_id="switch-d4",
        event_type="device_alert",
        level="warning",
        message="设备离线（心跳超时）",
        detail={"alert_key": "offline:switch-d4", "alert_type": "device_offline"},
        dedup_key="offline:switch-d4",
    )
    assert alert["delivery"] == "deduped"
    assert len(sent) == 1

    # 超过普通去重窗口 10 分钟但仍在离线冷却 360 分钟内：不重发
    clock["v"] += 600
    still = notifier.notify(
        device_id="switch-d4",
        event_type="device_offline",
        level="warning",
        message="设备离线（心跳超时）",
        dedup_key="offline:switch-d4",
    )
    assert still["delivery"] == "deduped"
    assert len(sent) == 1

    # 跨过 360 分钟冷却窗口后允许再次提醒
    clock["v"] += 360 * 60
    later = notifier.notify(
        device_id="switch-d4",
        event_type="device_offline",
        level="warning",
        message="设备离线（心跳超时）",
        dedup_key="offline:switch-d4",
    )
    assert later["delivery"] == "sent"
    assert len(sent) == 2


def test_notify_unconfigured_and_disabled(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path / "data", gateway_secret="secret", feishu_webhook=None)
    initialize_database(settings)
    notifier = NotificationService(settings, sender=lambda u, p: None)

    unconfigured = notifier.notify(device_id="switch-d4", event_type="device_online", message="上线")
    assert unconfigured["delivery"] == "unconfigured"

    _write(settings, {"notify.enabled": False})
    disabled = notifier.notify(device_id="switch-d4", event_type="device_online", message="上线")
    assert disabled["delivery"] == "disabled"


def test_test_send_reports_result_without_echoing_webhook(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path / "data", gateway_secret="secret", feishu_webhook=PLACEHOLDER_WEBHOOK)
    initialize_database(settings)
    sent: list[Any] = []
    notifier = NotificationService(settings, sender=lambda u, p: sent.append((u, dict(p))))

    ok = notifier.test_send()
    assert ok["ok"] is True
    assert ok["delivery"] == "sent"
    assert len(sent) == 1
    # 响应里不回显完整 Webhook
    assert PLACEHOLDER_WEBHOOK not in str(ok)

    no_hook = Settings(data_root=tmp_path / "data2", gateway_secret="secret", feishu_webhook=None)
    initialize_database(no_hook)
    missing = NotificationService(no_hook).test_send()
    assert missing["ok"] is False
    assert missing["delivery"] == "unconfigured"


def test_automation_retry_and_timeout_cleanup(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path / "data", gateway_secret="secret")
    initialize_database(settings)
    notifier = NotificationService(settings, sender=lambda u, p: None)
    devices = DeviceService(settings, notifier=notifier)

    devices.register(device_id="switch-d4", hostname="emu", firmware="v37")
    task = devices.dispatch(
        device_id="switch-d4",
        action="screenshot",
        title_id="",
        title="截图",
        nsp_url="",
        confirmed=True,
    )
    task_id = task["id"]

    # 失败：开启重试、上限 1 次 → 瞬时错误（超时）重新入队
    _write(settings, {"automation.retry_failed": True, "automation.max_retries": 1})
    devices.report_task("switch-d4", task_id, "failed", result_code=1, result_msg="download timeout")
    row = devices.device_tasks("switch-d4")
    first = next(t for t in row if t["id"] == task_id)
    assert first["state"] == "dispatched"
    assert first["retries"] == 1

    # 再次失败：已达上限，保持 failed
    devices.report_task("switch-d4", task_id, "failed", result_code=1, result_msg="connection reset")
    row = devices.device_tasks("switch-d4")
    second = next(t for t in row if t["id"] == task_id)
    assert second["state"] == "failed"
    assert second["retries"] == 1

    # install 属禁止自动重派动作：即便瞬时错误也不自动重试
    install_task = devices.dispatch(
        device_id="switch-d4",
        action="install",
        title_id="010081a00ee62000",
        title="2048",
        nsp_url="https://example.invalid/game.nsp",
        confirmed=True,
    )
    devices.report_task(
        "switch-d4", install_task["id"], "failed", result_code=1, result_msg="download timeout"
    )
    install_row = next(t for t in devices.device_tasks("switch-d4") if t["id"] == install_task["id"])
    assert install_row["state"] == "failed"
    assert install_row["retries"] == 0

    # 超时清理：阈值 1 秒，新下发一条未回写任务并把更新时间拨到过去
    _write(settings, {"automation.timeout_cleanup_sec": 1, "automation.retry_failed": False})
    stuck = devices.dispatch(
        device_id="switch-d4",
        action="power_info",
        title_id="",
        title="电量查询",
        nsp_url="",
        confirmed=True,
    )
    stuck_id = stuck["id"]
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE device_tasks SET updated_at = ? WHERE id = ?",
            (int(time.time()) - 10, stuck_id),
        )
        conn.commit()
    finally:
        conn.close()
    stats = devices.automation_maintenance()
    assert stats["timed_out"] == 1
    row = devices.device_tasks("switch-d4")
    cleaned = next(t for t in row if t["id"] == stuck_id)
    assert cleaned["state"] == "failed"
    assert "超时" in cleaned["result_msg"]


def test_auto_shutdown_dispatch_when_enabled(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path / "data", gateway_secret="secret")
    initialize_database(settings)
    notifier = NotificationService(settings, sender=lambda u, p: None)
    devices = DeviceService(settings, notifier=notifier)

    devices.register(device_id="switch-d4", hostname="emu", firmware="v37")
    task = devices.dispatch(
        device_id="switch-d4",
        action="install",
        title_id="010081a00ee62000",
        title="2048",
        nsp_url="https://example.invalid/game.nsp",
        confirmed=True,
    )
    task_id = task["id"]

    # 默认关闭：安装完成不下发关机（仅 D30 自动清理唯一临时文件任务）
    devices.report_task("switch-d4", task_id, "done", result_msg="PUSH dl=1200 1200 install rc=0 ok")
    rows = devices.device_tasks("switch-d4")
    assert [t["action"] for t in rows if t["state"] == "dispatched"] == ["fs_delete"]

    # 开启自动关机：下一条安装完成下发关机任务并写审计
    _write(settings, {"automation.on_install_done_action": "shutdown"})
    second = devices.dispatch(
        device_id="switch-d4",
        action="install",
        title_id="010081a00ee62000",
        title="2048 第二版",
        nsp_url="https://example.invalid/game2.nsp",
        confirmed=True,
    )
    devices.report_task("switch-d4", second["id"], "done", result_msg="PUSH dl=1200 1200 install rc=0 ok")
    rows = devices.device_tasks("switch-d4")
    shutdown_tasks = [t for t in rows if t["action"] == "shutdown" and t["state"] == "dispatched"]
    assert len(shutdown_tasks) == 1

    conn = connect(settings.db_path)
    try:
        audit = conn.execute(
            "SELECT action FROM audit_logs WHERE action = 'device.auto_shutdown'"
        ).fetchall()
        assert len(audit) == 1
        events = conn.execute(
            "SELECT event_type FROM device_events WHERE event_type = 'auto_action'"
        ).fetchall()
        assert len(events) == 1
    finally:
        conn.close()


def test_activity_endpoint_and_settings_api(client: TestClient) -> None:
    # 先造一条事件：设备心跳上线
    reg = _register(client)
    client.post(
        "/api/devices/me/heartbeat",
        headers={"X-Device-Token": reg["token"]},
        json={"machine_state": "idle", "firmware": "v37"},
    )

    resp = client.get("/api/devices/switch-d4/activity", headers=_signed("GET", "/api/devices/switch-d4/activity"))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] >= 1
    assert body["items"][0]["event_type"] in {"device_online", "install_done", "install_failed"}

    missing = client.get("/api/devices/no-such-device/activity", headers=_signed("GET", "/api/devices/no-such-device/activity"))
    assert missing.status_code == 404

    # 通知配置只读回显：只有开关与布尔/计数，不含 Webhook 地址
    cfg = client.get("/api/settings/notify", headers=_signed("GET", "/api/settings/notify")).json()["config"]
    assert "webhook_configured" in cfg
    assert set(cfg) >= {
        "enabled", "on_install", "on_device_state", "on_transfer", "on_screenshot_fail",
        "rate_limit_per_minute", "dedup_window_sec", "retry_failed", "max_retries",
        "timeout_cleanup_sec", "on_install_done_action",
        "retry_devices", "retry_actions", "retry_window_sec", "retry_max_concurrent",
    }

    # 非法动作值被拒绝；合法值须二次确认后写入
    bad = client.put(
        "/api/settings",
        headers=_signed("PUT", "/api/settings"),
        json={"settings": {"automation.on_install_done_action": "reboot"}},
    )
    assert bad.status_code == 400
    no_confirm = client.put(
        "/api/settings",
        headers=_signed("PUT", "/api/settings"),
        json={"settings": {"automation.on_install_done_action": "shutdown"}},
    )
    assert no_confirm.status_code == 400
    ok = client.put(
        "/api/settings",
        headers=_signed("PUT", "/api/settings"),
        json={"settings": {"automation.on_install_done_action": "shutdown"}, "confirmed": True},
    )
    assert ok.status_code == 200
    assert ok.json()["settings"]["automation.on_install_done_action"] == "shutdown"
