"""E5 设备 Token 轮换安全：确认门禁/旧 token 失效/一次性明文/审计不落凭据（docs/17 §E5）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import sign_headers


def _admin_post(client: TestClient, path: str, body: dict) -> dict:
    resp = client.post(path, json=body, headers=sign_headers(method="POST", path=path))
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


def test_rotate_requires_confirmed_gate(client: TestClient) -> None:
    created = _admin_post(client, "/api/devices", {"name": "门禁设备"})
    device_id = created["device"]["device_id"]
    path = f"/api/devices/{device_id}/token/rotate"

    # 未带 confirmed → 400，服务端强制，不信任前端
    missing = client.post(path, json={}, headers=sign_headers(method="POST", path=path))
    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"

    false_value = client.post(
        path, json={"confirmed": False}, headers=sign_headers(method="POST", path=path)
    )
    assert false_value.status_code == 400

    ok = client.post(path, json={"confirmed": True}, headers=sign_headers(method="POST", path=path))
    assert ok.status_code == 200


def test_old_token_invalidated_and_new_token_works_once_in_response(client: TestClient) -> None:
    created = _admin_post(client, "/api/devices", {"name": "轮换设备"})
    device_id = created["device"]["device_id"]
    old_token = created["token"]
    path = f"/api/devices/{device_id}/token/rotate"

    rotated = client.post(
        path, json={"confirmed": True}, headers=sign_headers(method="POST", path=path)
    ).json()
    new_token = rotated["token"]
    assert new_token and new_token != old_token

    # 旧 token 立即失效
    assert (
        client.get("/api/devices/me/tasks", headers={"X-Device-Token": old_token}).status_code == 401
    )
    # 新 token 可用
    heartbeat = client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle"},
        headers={"X-Device-Token": new_token},
    )
    assert heartbeat.status_code == 200

    # 配置下载接口只在 admin 显式取配置时返回 token；设备列表不回显明文
    listed = client.get("/api/devices", headers=sign_headers(path="/api/devices"))
    row = next(item for item in listed.json()["items"] if item["device_id"] == device_id)
    assert "token" not in row
    assert row["token_hint"]


def test_audit_logs_do_not_leak_token_plaintext(client: TestClient) -> None:
    created = _admin_post(client, "/api/devices", {"name": "审计设备"})
    device_id = created["device"]["device_id"]
    old_token = created["token"]
    path = f"/api/devices/{device_id}/token/rotate"
    rotated = client.post(
        path, json={"confirmed": True}, headers=sign_headers(method="POST", path=path)
    ).json()
    new_token = rotated["token"]

    logs = client.get("/api/audit-logs", headers=sign_headers(path="/api/audit-logs")).json()["items"]
    blob = "\n".join(
        f"{item['action']} {item['method']} {item['path']} {item.get('detail', '')}"
        for item in logs
    )
    assert old_token not in blob
    assert new_token not in blob
    # 审计动作留痕
    assert any(item["action"] == "device.token.rotate" for item in logs)


def test_rotate_response_does_not_echo_old_token(client: TestClient) -> None:
    created = _admin_post(client, "/api/devices", {"name": "回显设备"})
    device_id = created["device"]["device_id"]
    old_token = created["token"]
    path = f"/api/devices/{device_id}/token/rotate"
    rotated = client.post(
        path, json={"confirmed": True}, headers=sign_headers(method="POST", path=path)
    ).json()
    raw = str(rotated)
    assert old_token not in raw
    assert rotated["token"]
