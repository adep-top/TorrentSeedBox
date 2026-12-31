"""G1：诊断包实时抓取设备 sys25.log 尾部（只读）单测。

口径：复用 v47 既有 `LS`/`GET` 只读协议；离线 / 超时 / 权限失败 / 文件不存在 / 回包异常
一律降级为 ``available=False``，不阻塞其它分区；内部任务回包读取后即脱敏覆盖，平台库不留存原文。
"""

from __future__ import annotations

import time
from typing import Any

from fastapi.testclient import TestClient

from app.db import connect
from app.devices import (
    _LOG_FETCH_MAX_BYTES,
    _LOG_FETCH_MAX_LINES,
    _parse_get_result,
    _parse_ls_entry_size,
)
from tests.conftest import app_for
from tests.test_devices import _admin_post

_HEARTBEAT_MINIMAL = {"machine_state": "idle"}


def _online_device(client: TestClient) -> tuple[str, str]:
    created = _admin_post(client, "/api/devices", {"name": "日志抓取设备"}).json()
    device_id = created["device"]["device_id"]
    token = created["token"]
    hb = client.post(
        "/api/devices/me/heartbeat",
        json=_HEARTBEAT_MINIMAL,
        headers={"X-Device-Token": token},
    )
    assert hb.status_code == 200, hb.text
    return device_id, token


# —— 协议解析（纯函数） ——


def test_parse_ls_entry_size_hit_and_miss() -> None:
    msg = "OK\nF sys25.log 765852\nD crash_reports 0\nEND\n"
    assert _parse_ls_entry_size(msg, "sys25.log") == 765852
    assert _parse_ls_entry_size("OK\nF other 10\nEND", "sys25.log") is None
    assert _parse_ls_entry_size("", "sys25.log") is None


def test_parse_get_result_ok_body() -> None:
    body = "\n".join(f"line {i}" for i in range(1, 6))
    parsed = _parse_get_result(f"OK 83616 16384\n{body}", max_bytes=_LOG_FETCH_MAX_BYTES, max_lines=_LOG_FETCH_MAX_LINES)
    assert parsed is not None
    assert parsed["available"] is True
    assert len(parsed["tail_lines"]) == 5
    assert parsed["tail_bytes"] > 0
    assert parsed["tail_lines"][-1] == "line 5"


def test_parse_get_result_truncated_to_tail_lines() -> None:
    lines = [f"line {i}" for i in range(300)]
    msg = "OK 0 16384\n" + "\n".join(lines)
    parsed = _parse_get_result(msg, max_bytes=_LOG_FETCH_MAX_BYTES, max_lines=_LOG_FETCH_MAX_LINES)
    assert parsed is not None
    assert len(parsed["tail_lines"]) == _LOG_FETCH_MAX_LINES
    assert parsed["tail_lines"][0] == "line 100"
    assert parsed["tail_lines"][-1] == "line 299"


def test_parse_get_result_truncated_to_tail_bytes() -> None:
    lines = ["x" * 200 for _ in range(200)]  # 单行 200 B，合计约 40 KiB，超 16 KiB
    msg = "OK 0 16384\n" + "\n".join(lines)
    parsed = _parse_get_result(msg, max_bytes=_LOG_FETCH_MAX_BYTES, max_lines=_LOG_FETCH_MAX_LINES)
    assert parsed is not None
    assert parsed["tail_bytes"] <= _LOG_FETCH_MAX_BYTES


def test_parse_get_result_rejects_bad_header() -> None:
    assert _parse_get_result("ERR open 0x00000002", max_bytes=1024, max_lines=50) is None
    assert _parse_get_result("", max_bytes=1024, max_lines=50) is None
    assert _parse_get_result("PONG v47", max_bytes=1024, max_lines=50) is None


# —— 服务级：降级分支 ——


def test_offline_device_degrades_without_dispatching(client: TestClient) -> None:
    created = _admin_post(client, "/api/devices", {"name": "离线设备"}).json()
    device_id = created["device"]["device_id"]
    app = app_for(client)
    svc = app.state.devices

    result = svc.read_device_log_tail(device_id)
    assert result["available"] is False
    assert result["reason"] == "offline"

    conn = connect(svc.settings.db_path)
    try:
        rows = conn.execute(
            "SELECT COUNT(*) AS n FROM device_tasks WHERE device_id = ?", (device_id,)
        ).fetchone()
    finally:
        conn.close()
    assert rows["n"] == 0  # 离线未派发任何内部任务


def _ls_ok() -> dict[str, Any]:
    return {"id": 0, "state": "done", "result_msg": "OK\nF sys25.log 100000\nEND", "result_code": 0}


def _get_ok(secret: str) -> dict[str, Any]:
    return {"id": 0, "state": "done", "result_msg": f"OK 83616 16384\nboot line 1\n{secret}", "result_code": 0}


def test_ls_missing_file_degrades_to_file_not_found(
    client: TestClient, monkeypatch: Any
) -> None:
    device_id, _ = _online_device(client)
    app = app_for(client)
    svc = app.state.devices

    def _ls(tid: int, _deadline: float, _poll: float) -> dict[str, Any]:
        return {"id": tid, "state": "done", "result_msg": "OK\nEND", "result_code": 0}

    monkeypatch.setattr(svc, "_wait_task_terminal", _ls)
    result = svc.read_device_log_tail(device_id)
    assert result["available"] is False
    assert result["reason"] == "file_not_found"


def test_get_timeout_degrades_without_blocking(
    client: TestClient, monkeypatch: Any
) -> None:
    device_id, _ = _online_device(client)
    app = app_for(client)
    svc = app.state.devices
    # 调用顺序：首轮 LS → 首轮 GET(超时) → 第二轮复用大小跳过 LS → GET(超时)。
    queue: list[dict[str, Any] | None] = [_ls_ok(), None, None]
    calls: list[str] = []

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any] | None:
        calls.append("ls" if len(calls) == 0 else "get")
        return queue.pop(0)

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    result = svc.read_device_log_tail(device_id)
    assert result["available"] is False
    assert result["reason"] == "timeout"
    assert calls == ["ls", "get", "get"]  # 第二轮复用大小未重跑 LS


def test_get_bad_response_degrades_to_device_error(
    client: TestClient, monkeypatch: Any
) -> None:
    device_id, _ = _online_device(client)
    app = app_for(client)
    svc = app.state.devices
    bad = {"id": 0, "state": "failed", "result_msg": "ERR open 0x00000002", "result_code": 1}
    queue: list[dict[str, Any] | None] = [_ls_ok(), bad, bad]
    calls: list[str] = []

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any] | None:
        calls.append("ls" if len(calls) == 0 else "get")
        return queue.pop(0)

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    result = svc.read_device_log_tail(device_id)
    assert result["available"] is False
    assert result["reason"] == "device_error"
    assert calls == ["ls", "get", "get"]


# —— 服务级：成功路径 + 脱敏覆盖 ——


def _stored_tasks(svc: Any, device_id: str) -> list[dict[str, Any]]:
    conn = connect(svc.settings.db_path)
    try:
        rows = conn.execute(
            "SELECT action, result_msg FROM device_tasks WHERE device_id = ? ORDER BY id ASC",
            (device_id,),
        ).fetchall()
    finally:
        conn.close()
    return [{"action": r["action"], "result_msg": r["result_msg"]} for r in rows]


# —— H3：冷启动预算内重试 ——


def test_first_ls_timeout_retries_once_and_succeeds(
    client: TestClient, monkeypatch: Any
) -> None:
    device_id, _ = _online_device(client)
    app = app_for(client)
    svc = app.state.devices
    secret = "sys25-retry-secret-zx98765"
    # 调用顺序：首轮 LS(超时) → 第二轮 LS(成功) → 第二轮 GET(成功)。
    queue: list[dict[str, Any] | None] = [None, _ls_ok(), _get_ok(secret)]
    calls: list[str] = []

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any] | None:
        calls.append("ls" if len(calls) < 2 else "get")
        return queue.pop(0)

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    result = svc.read_device_log_tail(device_id, timeout_sec=10, ls_budget_sec=3)

    assert result["available"] is True
    assert result["source"] == "device_real_time"
    assert result["retried"] is True
    assert calls == ["ls", "ls", "get"]
    assert secret in result["tail_lines"][-1]

    # 重试不产生写命令；平台库不留存日志原文（回包读取后即脱敏覆盖）。
    rows = _stored_tasks(svc, device_id)
    assert [r["action"] for r in rows] == ["fs_list", "fs_list", "fs_read"]
    for row in rows:
        assert secret not in str(row["result_msg"])
        assert "redacted" in str(row["result_msg"])


def test_retry_reuses_ls_size_only_one_fs_list(
    client: TestClient, monkeypatch: Any
) -> None:
    """首轮 LS 成功、GET 可重试失败；第二轮复用首轮大小跳过 LS，仅补 GET。"""
    device_id, _ = _online_device(client)
    app = app_for(client)
    svc = app.state.devices
    secret = "sys25-reuse-size-secret-987"
    bad = {"id": 0, "state": "failed", "result_msg": "ERR open 0x00000002", "result_code": 1}
    # 调用顺序：首轮 LS → 首轮 GET(失败) → 第二轮 GET(成功，复用大小不重跑 LS)。
    queue: list[dict[str, Any] | None] = [_ls_ok(), bad, _get_ok(secret)]
    calls: list[str] = []

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any] | None:
        calls.append("ls" if len(calls) == 0 else "get")
        return queue.pop(0)

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    result = svc.read_device_log_tail(device_id, timeout_sec=10, ls_budget_sec=3)

    assert result["available"] is True
    assert result["retried"] is True
    assert calls == ["ls", "get", "get"]  # 第二轮未重复 fs_list
    rows = _stored_tasks(svc, device_id)
    assert [r["action"] for r in rows] == ["fs_list", "fs_read", "fs_read"]
    assert result["attempt_count"] == 2
    assert len(result["attempts"]) == 2
    assert result["ls_ms"] >= 0
    assert result["get_ms"] >= 0
    for attempt in result["attempts"]:
        assert {"ls_ms", "get_ms", "reason", "available"} <= set(attempt)
    for row in rows:
        assert secret not in str(row["result_msg"])


def test_success_path_exposes_attempt_timing(
    client: TestClient, monkeypatch: Any
) -> None:
    device_id, _ = _online_device(client)
    app = app_for(client)
    svc = app.state.devices

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any]:
        if tid % 2 == 1:
            return {"id": tid, "state": "done", "result_msg": "OK\nF sys25.log 100000\nEND", "result_code": 0}
        return {"id": tid, "state": "done", "result_msg": "OK 83616 16384\nboot line", "result_code": 0}

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    result = svc.read_device_log_tail(device_id)

    assert result["available"] is True
    assert result["attempt_count"] == 1
    assert len(result["attempts"]) == 1
    assert result["ls_ms"] >= 0
    assert result["get_ms"] >= 0
    assert result["attempts"][0]["reason"] is None


def test_two_rounds_both_fail_degrades_without_blocking(
    client: TestClient, monkeypatch: Any
) -> None:
    device_id, _ = _online_device(client)
    app = app_for(client)
    svc = app.state.devices
    # 两轮 LS 均超时；GET 未被派发。
    queue: list[dict[str, Any] | None] = [None, None]
    calls: list[str] = []

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any] | None:
        calls.append("ls")
        return queue.pop(0)

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    result = svc.read_device_log_tail(device_id, timeout_sec=10, ls_budget_sec=3)

    assert result["available"] is False
    assert result["reason"] == "timeout"
    assert result["retried"] is True
    assert calls == ["ls", "ls"]
    rows = _stored_tasks(svc, device_id)
    assert len(rows) == 2  # 两轮 LS 内部任务；均已脱敏覆盖
    for row in rows:
        assert "redacted" in str(row["result_msg"])


def test_retry_stays_within_total_budget(
    client: TestClient, monkeypatch: Any
) -> None:
    device_id, _ = _online_device(client)
    app = app_for(client)
    svc = app.state.devices

    deadlines: list[float] = []
    total_budget = 6.0
    started = time.monotonic()
    queue: list[dict[str, Any] | None] = [None, _ls_ok(), _get_ok("x")]

    def _wait(tid: int, deadline: float, _poll: float) -> dict[str, Any] | None:
        deadlines.append(deadline)
        return queue.pop(0)

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    result = svc.read_device_log_tail(
        device_id, timeout_sec=total_budget, ls_budget_sec=3.0
    )

    assert result["available"] is True
    # 每一跳截止线都不超出总预算（秒级余量覆盖测试夹具与内部 started 的微秒差）；总耗时不放大到预算之外。
    for deadline in deadlines:
        assert deadline - started <= total_budget + 1.0
    assert result["elapsed_ms"] <= int(total_budget * 1000) + 500


def test_retry_does_not_dispatch_write_command(
    client: TestClient, monkeypatch: Any
) -> None:
    device_id, _ = _online_device(client)
    app = app_for(client)
    svc = app.state.devices
    queue: list[dict[str, Any] | None] = [None, _ls_ok(), _get_ok("x")]

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any] | None:
        return queue.pop(0)

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    svc.read_device_log_tail(device_id, timeout_sec=10, ls_budget_sec=3)

    rows = _stored_tasks(svc, device_id)
    write_actions = {"install", "note", "reboot", "shutdown", "app_uninstall", "app_exit",
                     "fs_delete", "fs_mkdir", "fs_move"}
    assert not {r["action"] for r in rows} & write_actions


def test_success_path_parses_tail_and_scrubs_stored_result(
    client: TestClient, monkeypatch: Any
) -> None:
    device_id, _ = _online_device(client)
    app = app_for(client)
    svc = app.state.devices
    secret = "sys25-secret-token-abc12345"

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any]:
        if tid % 2 == 1:
            return {"id": tid, "state": "done", "result_msg": "OK\nF sys25.log 100000\nEND", "result_code": 0}
        return {"id": tid, "state": "done", "result_msg": f"OK 83616 16384\nboot line 1\n{secret}", "result_code": 0}

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    result = svc.read_device_log_tail(device_id)

    assert result["available"] is True
    assert result["source"] == "device_real_time"
    assert result["file_bytes"] == 100000
    assert result["truncated"] is True
    assert result["tail_lines"] == ["boot line 1", secret]
    assert result["elapsed_ms"] >= 0

    # 平台库不留存日志原文：内部任务回包读取后即被脱敏覆盖。
    conn = connect(svc.settings.db_path)
    try:
        rows = conn.execute(
            "SELECT action, result_msg FROM device_tasks WHERE device_id = ?", (device_id,)
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 2
    for row in rows:
        assert secret not in str(row["result_msg"])
        assert "redacted" in str(row["result_msg"])
