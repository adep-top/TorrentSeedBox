"""§R R3：权限矩阵漏测路由的门禁与审计收口（docs/17 §R，矩阵见 docs/21-permission-matrix.md）。

在既有单测基础上补齐「曾被漏测」路径的三身份门禁与审计字段断言：

- `/api/device-assets`：匿名 401 / 只读 403 / 管理员 200；
- `/api/devices/{id}/onboarding/conf`：三身份门禁 + 审计 action/actor/target（既有 test_onboarding
  已覆盖下载内容与脱敏，本文件只补门禁与审计字段口径，不重复断言正文）；
- `/api/devices/{id}/tasks/{tid}/retry`：匿名 401 / 只读 403 / 管理员重试落审计；
- 维护干跑（preview）/ 执行（run）/ 巡检（inspect）：匿名 401、只读 403、管理员落审计；
- 设备 Token 轮换 / 回滚：匿名 401、只读 403、管理员成功落审计（含确认门禁）；
- 诊断包下载：匿名 401、只读 403、管理员导出落审计。

全部用 tmp_path 本地夹具 + FakeTorrentEngine，不连真机、不写生产库。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import sign_headers

ADMIN_EMAIL = "adep@foxmail.com"
READONLY_EMAIL = "guest@example.test"


def _admin(method: str, path: str) -> dict[str, str]:
    return sign_headers(method=method, path=path)


def _readonly(method: str, path: str) -> dict[str, str]:
    return sign_headers(method=method, path=path, email=READONLY_EMAIL)


def _admin_create_device(client: TestClient, name: str = "矩阵门禁设备") -> dict:
    resp = client.post("/api/devices", json={"name": name}, headers=_admin("POST", "/api/devices"))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _seed_self_device(client: TestClient, device_id: str = "switch-perm") -> dict:
    resp = client.post(
        "/api/devices/register",
        json={"device_id": device_id, "hostname": "emu-switch", "firmware": "v49"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _audit_rows(client: TestClient, action: str) -> list[dict]:
    logs = client.get("/api/audit-logs", headers=_admin("GET", "/api/audit-logs")).json()["items"]
    return [row for row in logs if row["action"] == action]


def _ok_row(rows: list[dict]) -> dict:
    """审计日志按 id 倒序返回；取最新一条成功（2xx）记录。"""
    ok = [row for row in rows if row["result"] == "ok"]
    assert ok, "未找到成功落库的审计记录"
    return ok[0]


def test_device_assets_gate_anon_readonly_admin(client: TestClient) -> None:
    anon = client.get("/api/device-assets")
    assert anon.status_code == 401
    assert anon.json()["error"]["code"].startswith("TSB_AUTH_")

    readonly = client.get("/api/device-assets", headers=_readonly("GET", "/api/device-assets"))
    assert readonly.status_code == 403
    assert readonly.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"

    admin = client.get("/api/device-assets", headers=_admin("GET", "/api/device-assets"))
    assert admin.status_code == 200, admin.text


def test_onboarding_conf_gate_and_audit_fields(client: TestClient) -> None:
    created = _admin_create_device(client)
    device_id = created["device"]["device_id"]
    path = f"/api/devices/{device_id}/onboarding/conf"

    anon = client.get(path)
    assert anon.status_code == 401
    assert anon.json()["error"]["code"].startswith("TSB_AUTH_")

    readonly = client.get(path, headers=_readonly("GET", path))
    assert readonly.status_code == 403
    assert readonly.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"

    admin = client.get(path, headers=_admin("GET", path))
    assert admin.status_code == 200, admin.text

    rows = _audit_rows(client, "device.onboarding_conf_download")
    mine = [row for row in rows if row["target"] == device_id]
    assert mine, "向导 conf 下载未落审计"
    row = _ok_row(mine)
    assert row["actor_email"] == ADMIN_EMAIL
    assert row["actor_role"] == "admin"


def test_maintenance_preview_run_inspect_gate_and_audit(client: TestClient) -> None:
    paths = {
        "maintenance.cleanup_preview": "/api/maintenance/cleanup/preview",
        "maintenance.cleanup_run": "/api/maintenance/cleanup/run",
        "maintenance.inspect_check": "/api/maintenance/inspect/check",
    }
    for action, path in paths.items():
        anon = client.post(path, json={})
        assert anon.status_code == 401, f"{action} 匿名"
        assert anon.json()["error"]["code"].startswith("TSB_AUTH_")

        readonly = client.post(path, json={}, headers=_readonly("POST", path))
        assert readonly.status_code == 403, f"{action} 只读"
        assert readonly.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"

    # 管理员：干跑预演 + 巡检评估落审计（执行模式在隔离库 dry_run=true，不删任何正式文件）
    preview = client.post("/api/maintenance/cleanup/preview", headers=_admin("POST", "/api/maintenance/cleanup/preview"))
    assert preview.status_code == 200, preview.text
    preview_rows = _audit_rows(client, "maintenance.cleanup_preview")
    assert preview_rows, "维护干跑未落审计"
    preview_row = _ok_row(preview_rows)
    assert preview_row["actor_email"] == ADMIN_EMAIL
    assert preview_row["actor_role"] == "admin"

    inspect = client.post("/api/maintenance/inspect/check", headers=_admin("POST", "/api/maintenance/inspect/check"))
    assert inspect.status_code == 200, inspect.text

    run = client.post(
        "/api/maintenance/cleanup/run",
        json={"dry_run": True, "confirmed": True},
        headers=_admin("POST", "/api/maintenance/cleanup/run"),
    )
    assert run.status_code == 200, run.text
    run_rows = _audit_rows(client, "maintenance.cleanup_run")
    assert run_rows, "维护执行未落审计"
    run_row = _ok_row(run_rows)
    assert run_row["actor_email"] == ADMIN_EMAIL
    assert run_row["actor_role"] == "admin"


def test_token_rotate_revert_gate_and_audit(client: TestClient) -> None:
    created = _admin_create_device(client)
    device_id = created["device"]["device_id"]
    rotate_path = f"/api/devices/{device_id}/token/rotate"
    revert_path = f"/api/devices/{device_id}/token/rotate/revert"

    anon = client.post(rotate_path, json={"confirmed": True})
    assert anon.status_code == 401
    assert anon.json()["error"]["code"].startswith("TSB_AUTH_")

    readonly = client.post(rotate_path, json={"confirmed": True}, headers=_readonly("POST", rotate_path))
    assert readonly.status_code == 403
    assert readonly.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"

    # 管理员轮换：确认门禁 + 审计 action/actor/target
    missing = client.post(rotate_path, json={}, headers=_admin("POST", rotate_path))
    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"

    rotated = client.post(rotate_path, json={"confirmed": True}, headers=_admin("POST", rotate_path))
    assert rotated.status_code == 200, rotated.text
    rotate_rows = [row for row in _audit_rows(client, "device.token.rotate") if row["target"] == device_id]
    assert rotate_rows, "Token 轮换未落审计"
    rotate_row = _ok_row(rotate_rows)
    assert rotate_row["actor_email"] == ADMIN_EMAIL
    assert rotate_row["actor_role"] == "admin"

    revert_anon = client.post(revert_path, json={"confirmed": True})
    assert revert_anon.status_code == 401

    revert_readonly = client.post(revert_path, json={"confirmed": True}, headers=_readonly("POST", revert_path))
    assert revert_readonly.status_code == 403

    reverted = client.post(revert_path, json={"confirmed": True}, headers=_admin("POST", revert_path))
    assert reverted.status_code == 200, reverted.text
    revert_rows = [row for row in _audit_rows(client, "device.token.revert") if row["target"] == device_id]
    assert revert_rows, "Token 回滚未落审计"
    revert_row = _ok_row(revert_rows)
    assert revert_row["actor_email"] == ADMIN_EMAIL
    assert revert_row["actor_role"] == "admin"


def test_diagnostic_pack_gate_and_audit(client: TestClient) -> None:
    device = _seed_self_device(client)
    device_id = device["device_id"]
    path = f"/api/devices/{device_id}/diagnostic-pack?format=json"

    anon = client.get(path)
    assert anon.status_code == 401
    assert anon.json()["error"]["code"].startswith("TSB_AUTH_")

    readonly = client.get(path, headers=_readonly("GET", path))
    assert readonly.status_code == 403
    assert readonly.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"

    admin = client.get(path, headers=_admin("GET", path))
    assert admin.status_code == 200, admin.text

    rows = [row for row in _audit_rows(client, "device.diagnostic_pack") if row["target"] == device_id]
    assert rows, "诊断包导出未落审计"
    row = _ok_row(rows)
    assert row["actor_email"] == ADMIN_EMAIL
    assert row["actor_role"] == "admin"


def test_device_task_retry_gate_and_audit(client: TestClient) -> None:
    device = _seed_self_device(client, "switch-retry")
    token = device["token"]
    dispatch_path = "/api/devices/switch-retry/dispatch"
    dispatched = client.post(
        dispatch_path,
        json={"action": "screenshot", "title": "重试门禁"},
        headers=_admin("POST", dispatch_path),
    )
    assert dispatched.status_code == 201, dispatched.text
    task_id = dispatched.json()["task"]["id"]

    reported = client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={"state": "failed", "result_code": 1, "result_msg": "timeout"},
        headers={"X-Device-Token": token},
    )
    assert reported.status_code == 200, reported.text

    retry_path = f"/api/devices/switch-retry/tasks/{task_id}/retry"
    anon = client.post(retry_path, json={"confirmed": True})
    assert anon.status_code == 401
    assert anon.json()["error"]["code"].startswith("TSB_AUTH_")

    readonly = client.post(retry_path, json={"confirmed": True}, headers=_readonly("POST", retry_path))
    assert readonly.status_code == 403
    assert readonly.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"

    retried = client.post(retry_path, json={"confirmed": True}, headers=_admin("POST", retry_path))
    assert retried.status_code == 200, retried.text
    rows = [row for row in _audit_rows(client, "device.task_retry") if row["target"] == str(task_id)]
    assert rows, "任务重试未落审计"
    row = _ok_row(rows)
    assert row["actor_email"] == ADMIN_EMAIL
    assert row["actor_role"] == "admin"
