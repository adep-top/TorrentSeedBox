"""E3 崩溃感知与上报测试：解析 / 脱敏 / 限长 / 去重 / 失败隔离 / 心跳与自上报接入。

夹具为历史复盘样例（representative sample），不伪造真机新崩溃；Webhook 用占位地址。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.crash_reports import CrashReportService, parse_crash, redact, tail_text
from app.db import connect, initialize_database
from app.notifications import NotificationService

FIXTURES = Path(__file__).parent / "fixtures"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parse_crash_report_extracts_fields() -> None:
    parsed = parse_crash(_read("switch_crash_report.txt"))
    assert parsed["recognized"] is True
    assert parsed["error_code"] == "2168-0002"
    assert parsed["hex_code"] == "0x4a8"
    assert parsed["program_id"] == "010000000000dba2"
    assert parsed["severity"] == "critical"
    assert "Abort reason" in parsed["summary"]


def test_parse_sys25_tail_recognizes_fatal_signal() -> None:
    parsed = parse_crash(_read("sys25_tail.txt"))
    assert parsed["recognized"] is True
    assert parsed["severity"] == "critical"
    assert parsed["program_id"] == "010000000000dba2"
    assert "abort=0x4a8" in parsed["summary"]


def test_redact_strips_url_token_ip() -> None:
    text = (
        "POST https://box.example.invalid/api/me/heartbeat token=abc123secret "
        "from 10.0.99.229 X-Device-Token: topsecret99"
    )
    out = redact(text)
    assert "https://" not in out
    assert "abc123secret" not in out
    assert "10.0.99.229" not in out
    assert "topsecret99" not in out
    assert "<redacted-url>" in out


def test_tail_text_respects_byte_cap() -> None:
    text = "字" * 10000  # 每字 3 字节
    out = tail_text(text, max_bytes=512)
    assert len(out.encode("utf-8")) <= 512


def _notifier(settings: Settings) -> tuple[NotificationService, list[Any]]:
    sent: list[Any] = []

    def sender(url: str, payload: Any) -> None:
        sent.append((url, dict(payload)))

    return NotificationService(settings, sender=sender), sent


def test_ingest_records_event_and_dedups(tmp_path: Path) -> None:
    settings = Settings(
        data_root=tmp_path / "data", gateway_secret="secret",
        feishu_webhook="https://example.invalid/webhook-crash",
    )
    initialize_database(settings)
    notifier, sent = _notifier(settings)
    svc = CrashReportService(notifier)

    report = _read("switch_crash_report.txt")
    first = svc.ingest("sw-1", report, source="crash_report", firmware="v43")
    assert first["recognized"] is True
    assert first["detail"]["error_code"] == "2168-0002"

    second = svc.ingest("sw-1", report, source="crash_report", firmware="v43")
    assert second["recognized"] is True
    assert second["event"]["delivery"] == "deduped"
    assert len(sent) == 1

    conn = connect(settings.db_path)
    try:
        rows = conn.execute(
            "SELECT event_type, delivery FROM device_events WHERE device_id = ?", ("sw-1",)
        ).fetchall()
        crashes = [r for r in rows if r["event_type"] == "device_crash"]
        # D41：冷却窗口内重复崩溃只落首条 sent，deduped 重复项不再插行（防心跳刷屏）。
        assert len(crashes) == 1
        assert sum(r["delivery"] == "sent" for r in crashes) == 1
    finally:
        conn.close()


def test_ingest_resends_after_dedup_window(tmp_path: Path, monkeypatch: Any) -> None:
    """窗口过后同一崩溃仍可重新 sent；窗口内重复不补 deduped 行。"""
    from app import notifications as notify_mod

    settings = Settings(
        data_root=tmp_path / "data", gateway_secret="secret",
        feishu_webhook="https://example.invalid/webhook-crash",
    )
    initialize_database(settings)
    notifier, sent = _notifier(settings)
    svc = CrashReportService(notifier)

    clock = {"v": int(time.time())}
    monkeypatch.setattr(notify_mod, "_now", lambda: clock["v"])

    report = _read("switch_crash_report.txt")
    first = svc.ingest("sw-4", report, source="crash_report", firmware="v45")
    assert first["event"]["delivery"] == "sent"

    clock["v"] += 601  # 越过默认 600s 去重窗口
    second = svc.ingest("sw-4", report, source="crash_report", firmware="v45")
    assert second["event"]["delivery"] == "sent"
    assert len(sent) == 2

    conn = connect(settings.db_path)
    try:
        rows = conn.execute(
            "SELECT event_type, delivery FROM device_events WHERE device_id = ?", ("sw-4",)
        ).fetchall()
        crashes = [r for r in rows if r["event_type"] == "device_crash"]
        assert len(crashes) == 2
        assert all(r["delivery"] == "sent" for r in crashes)
    finally:
        conn.close()


def test_ingest_non_crash_text_is_skipped(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path / "data", gateway_secret="secret")
    notifier, sent = _notifier(settings)
    svc = CrashReportService(notifier)
    result = svc.ingest("sw-2", "[sys25] tick=1024 heartbeat ok\n", source="sys25")
    assert result["recognized"] is False
    assert result["event"] is None
    assert sent == []


def test_parse_failure_isolated_without_raise(tmp_path: Path, monkeypatch: Any) -> None:
    settings = Settings(data_root=tmp_path / "data", gateway_secret="secret")
    initialize_database(settings)
    notifier, _ = _notifier(settings)
    svc = CrashReportService(notifier)

    def _boom(_text: str) -> dict[str, Any]:
        raise RuntimeError("boom")

    monkeypatch.setattr("app.crash_reports.parse_crash", _boom)
    result = svc.ingest("sw-3", "some text", source="crash_report")
    assert result["recognized"] is False
    assert result["reason"] == "parse_failed"
    assert result["event"]["event_type"] == "device_crash_parse_failed"

    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT event_type, level FROM device_events WHERE device_id = ?", ("sw-3",)
        ).fetchone()
        assert row["event_type"] == "device_crash_parse_failed"
        assert row["level"] == "info"
    finally:
        conn.close()


def test_heartbeat_crash_payload_ingests(client: TestClient, settings: Settings) -> None:
    reg = client.post(
        "/api/devices/register",
        json={"device_id": "sw-hb", "hostname": "emu", "firmware": "v43"},
    ).json()
    token = reg["token"]
    hb = client.post(
        "/api/devices/me/heartbeat",
        json={
            "machine_state": "idle",
            "firmware": "v43",
            "crash": {"source": "crash_report", "text": _read("switch_crash_report.txt")},
        },
        headers={"X-Device-Token": token},
    )
    assert hb.status_code == 200, hb.text

    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT event_type, level, detail FROM device_events WHERE device_id = ?",
            ("sw-hb",),
        ).fetchone()
        assert row["event_type"] == "device_crash"
        assert row["level"] == "critical"
        assert "010000000000dba2" in row["detail"]
    finally:
        conn.close()


def test_self_crash_endpoint_requires_token(client: TestClient) -> None:
    no_token = client.post("/api/devices/me/crash", json={"text": "x"})
    assert no_token.status_code == 401

    reg = client.post(
        "/api/devices/register",
        json={"device_id": "sw-me", "hostname": "emu", "firmware": "v43"},
    ).json()
    ok = client.post(
        "/api/devices/me/crash",
        json={"text": _read("switch_crash_report.txt"), "source": "crash_report"},
        headers={"X-Device-Token": reg["token"]},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["recognized"] is True


def test_crash_event_category_and_title_registered() -> None:
    from app import notifications as n

    assert n._CATEGORY_BY_EVENT["device_crash"] == "on_device_state"
    assert n._TITLE_BY_EVENT["device_crash"] == "设备崩溃"
