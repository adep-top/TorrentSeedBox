"""E5 单设备 ACL：授权/越权 IDOR/默认兼容/管理员 bypass（docs/17 §E5）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.acl import DANGER, INSTALL, TRANSFER, VIEW, AclService, actor_from_identity
from app.auth import GatewayIdentity
from tests.conftest import app_for, sign_headers

_ADMIN = "adep@foxmail.com"
_GUEST = "guest@example.test"


def _headers(method: str, path: str, email: str) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers["X-Adep-Email"] = email
    return headers


def _admin_post(client: TestClient, path: str, body: dict) -> dict:
    resp = client.post(path, json=body, headers=sign_headers(method="POST", path=path))
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


def _make_device(client: TestClient, name: str) -> dict:
    return _admin_post(client, "/api/devices", {"name": name})["device"]


def _register_self(client: TestClient, device_id: str) -> None:
    resp = client.post("/api/devices/register", json={"device_id": device_id, "hostname": "sw"})
    assert resp.status_code == 201, resp.text


def test_admin_bypasses_acl_and_sees_all_devices(client: TestClient) -> None:
    _make_device(client, "设备甲")
    _make_device(client, "设备乙")
    listed = client.get("/api/devices", headers=_headers("GET", "/api/devices", _ADMIN))
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 2
    me = client.get("/api/me", headers=sign_headers(path="/api/me"))
    assert me.json()["permissions"]["all_devices"] is True


def test_default_semantics_unchanged_without_acl_entries(client: TestClient) -> None:
    _make_device(client, "设备丙")
    me = client.get("/api/me", headers=_headers("GET", "/api/me", _GUEST))
    perms = me.json()["permissions"]
    assert perms["all_devices"] is False
    assert perms["acl_configured"] is False
    assert perms["devices"] == {}
    # 未配置 ACL 的只读账号仍可查看现有设备（现状口径），不可写
    listed = client.get("/api/devices", headers=_headers("GET", "/api/devices", _GUEST))
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1


def test_acl_grant_restricts_device_visibility_and_blocks_idor(client: TestClient) -> None:
    a = _make_device(client, "授权设备")
    b = _make_device(client, "未授权设备")
    a_id, b_id = a["device_id"], b["device_id"]

    # 管理员为 guest 授予设备甲的 view 权限
    grant_path = f"/api/devices/{a_id}/acl"
    granted = client.put(
        grant_path,
        json={"actor_kind": "email", "actor_key": _GUEST, "permissions": [VIEW]},
        headers=sign_headers(method="PUT", path=grant_path),
    )
    assert granted.status_code == 200, granted.text
    assert granted.json()["entry"]["permissions"] == [VIEW]

    me = client.get("/api/me", headers=_headers("GET", "/api/me", _GUEST))
    perms = me.json()["permissions"]
    assert perms["acl_configured"] is True
    assert perms["devices"] == {a_id: [VIEW]}

    # 授权动作写审计，且中间件不重复入账
    logs = client.get("/api/audit-logs", headers=sign_headers(path="/api/audit-logs")).json()["items"]
    acl_events = [item for item in logs if item["action"] == "device.acl.update"]
    assert len(acl_events) == 1
    assert acl_events[0]["target"] == a_id

    # 列表只可见授权设备
    listed = client.get("/api/devices", headers=_headers("GET", "/api/devices", _GUEST))
    assert [item["device_id"] for item in listed.json()["items"]] == [a_id]

    # 授权设备只读 200；未授权设备详情/历史/应用/活动/传输均 404（防跨设备 IDOR）
    for sub in ("tasks", "apps", "activity", "transfers"):
        ok = client.get(f"/api/devices/{a_id}/{sub}", headers=_headers("GET", f"/api/devices/{a_id}/{sub}", _GUEST))
        assert ok.status_code == 200, f"{sub}: {ok.text}"
        denied = client.get(f"/api/devices/{b_id}/{sub}", headers=_headers("GET", f"/api/devices/{b_id}/{sub}", _GUEST))
        assert denied.status_code == 404, f"{sub}: {denied.text}"

    # ACL 明细仅管理员可见
    guest_list = client.get(grant_path, headers=_headers("GET", grant_path, _GUEST))
    assert guest_list.status_code == 403


def test_acl_permission_levels_and_revoke(client: TestClient) -> None:
    device = _make_device(client, "分级设备")
    device_id = device["device_id"]
    app = app_for(client)
    acl: AclService = app.state.acl
    actor = actor_from_identity(GatewayIdentity(user_id="g1", email=_GUEST, service="p"))

    # 初始无条目：view 放行（现状口径），写权限不放行
    assert acl.can(actor, device_id, VIEW) is True
    assert acl.can(actor, device_id, TRANSFER) is False
    assert acl.can(actor, device_id, INSTALL) is False
    assert acl.can(actor, device_id, DANGER) is False

    entry = acl.grant(device_id, "email", _GUEST, [TRANSFER, INSTALL], actor="admin")
    assert acl.can(actor, device_id, VIEW) is True
    assert acl.can(actor, device_id, TRANSFER) is True
    assert acl.can(actor, device_id, INSTALL) is True
    assert acl.can(actor, device_id, DANGER) is False

    assert acl.revoke(entry["id"], device_id) is True
    assert acl.can(actor, device_id, INSTALL) is False


def test_acl_upsert_validation_and_unknown_device(client: TestClient) -> None:
    device = _make_device(client, "校验设备")
    device_id = device["device_id"]

    bad_perm = client.put(
        f"/api/devices/{device_id}/acl",
        json={"actor_kind": "email", "actor_key": _GUEST, "permissions": ["root"]},
        headers=sign_headers(method="PUT", path=f"/api/devices/{device_id}/acl"),
    )
    assert bad_perm.status_code == 400

    bad_kind = client.put(
        f"/api/devices/{device_id}/acl",
        json={"actor_kind": "openid", "actor_key": _GUEST, "permissions": [VIEW]},
        headers=sign_headers(method="PUT", path=f"/api/devices/{device_id}/acl"),
    )
    assert bad_kind.status_code == 400

    missing = client.put(
        "/api/devices/switch-nope/acl",
        json={"actor_kind": "email", "actor_key": _GUEST, "permissions": [VIEW]},
        headers=sign_headers(method="PUT", path="/api/devices/switch-nope/acl"),
    )
    assert missing.status_code == 404

    # 撤销不存在条目 → 404
    revoked = client.delete(
        f"/api/devices/{device_id}/acl/99999",
        headers=sign_headers(method="DELETE", path=f"/api/devices/{device_id}/acl/99999"),
    )
    assert revoked.status_code == 404


def test_acl_granted_write_permission_reaches_device_action(client: TestClient) -> None:
    """D47：被授 transfer/install/danger 的非 admin 可调用对应设备写接口；缺权限 403，未授权设备 404，无条目只读 403。"""
    _register_self(client, "switch-w-1")
    _register_self(client, "switch-w-2")
    a_id, b_id = "switch-w-1", "switch-w-2"
    grant_path = f"/api/devices/{a_id}/acl"
    client.put(
        grant_path,
        json={"actor_kind": "email", "actor_key": _GUEST, "permissions": [VIEW, TRANSFER]},
        headers=sign_headers(method="PUT", path=grant_path),
    )

    # /api/me：被授可写权限，role=device
    me = client.get("/api/me", headers=_headers("GET", "/api/me", _GUEST))
    perms = me.json()["permissions"]
    assert perms["can_write"] is True
    assert perms["role"] == "device"
    assert perms["devices"] == {a_id: [VIEW, TRANSFER]}

    # 被授 transfer：创建传输 201
    ok = client.post(
        f"/api/devices/{a_id}/transfers",
        json={"direction": "download", "device_path": "/switch/nsp/x.nsp", "confirmed": True},
        headers=_headers("POST", f"/api/devices/{a_id}/transfers", _GUEST),
    )
    assert ok.status_code == 201, ok.text

    # 缺 install 权限：dispatch install 403 TSB_FORBIDDEN_DEVICE
    denied_install = client.post(
        f"/api/devices/{a_id}/dispatch",
        json={"action": "install", "nsp_url": "https://box.adep.top/s/x.nsp"},
        headers=_headers("POST", f"/api/devices/{a_id}/dispatch", _GUEST),
    )
    assert denied_install.status_code == 403
    assert denied_install.json()["error"]["code"] == "TSB_FORBIDDEN_DEVICE"

    # 缺 danger 权限：重启 403
    denied_danger = client.post(
        f"/api/devices/{a_id}/dispatch",
        json={"action": "reboot", "confirmed": True},
        headers=_headers("POST", f"/api/devices/{a_id}/dispatch", _GUEST),
    )
    assert denied_danger.status_code == 403
    assert denied_danger.json()["error"]["code"] == "TSB_FORBIDDEN_DEVICE"

    # 已配置 ACL 身份访问未授权设备：404（防跨设备 IDOR）
    other = client.post(
        f"/api/devices/{b_id}/transfers",
        json={"direction": "download", "device_path": "/switch/nsp/y.nsp", "confirmed": True},
        headers=_headers("POST", f"/api/devices/{b_id}/transfers", _GUEST),
    )
    assert other.status_code == 404

    # 无 ACL 条目的新身份：写请求被中间件只读拦截 403 TSB_FORBIDDEN_READONLY
    fresh = "fresh@example.test"
    ro = client.post(
        f"/api/devices/{a_id}/transfers",
        json={"direction": "download", "device_path": "/switch/nsp/z.nsp", "confirmed": True},
        headers=_headers("POST", f"/api/devices/{a_id}/transfers", fresh),
    )
    assert ro.status_code == 403
    assert ro.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"


def test_acl_install_danger_grants_succeed_on_device_actions(client: TestClient) -> None:
    """D47：被授 install/danger 的非 admin 可成功调用对应设备写接口。"""
    _register_self(client, "switch-id-1")
    a_id = "switch-id-1"
    grant_path = f"/api/devices/{a_id}/acl"
    client.put(
        grant_path,
        json={"actor_kind": "email", "actor_key": _GUEST, "permissions": [VIEW, INSTALL, DANGER]},
        headers=sign_headers(method="PUT", path=grant_path),
    )

    # install 授权：dispatch install 201
    install = client.post(
        f"/api/devices/{a_id}/dispatch",
        json={"action": "install", "nsp_url": "https://box.adep.top/s/y.nsp"},
        headers=_headers("POST", f"/api/devices/{a_id}/dispatch", _GUEST),
    )
    assert install.status_code == 201, install.text

    # danger 授权：reboot 201（服务端强制 confirmed）
    reboot = client.post(
        f"/api/devices/{a_id}/dispatch",
        json={"action": "reboot", "confirmed": True},
        headers=_headers("POST", f"/api/devices/{a_id}/dispatch", _GUEST),
    )
    assert reboot.status_code == 201, reboot.text

    # 未授权设备仍 404
    _register_self(client, "switch-id-2")
    other = client.post(
        "/api/devices/switch-id-2/dispatch",
        json={"action": "install", "nsp_url": "https://box.adep.top/s/z.nsp"},
        headers=_headers("POST", "/api/devices/switch-id-2/dispatch", _GUEST),
    )
    assert other.status_code == 404


def test_acl_admin_remains_full_access(client: TestClient) -> None:
    """管理员全权 bypass：dispatch/传输/重置 Token/ACL 管理不受分级限制。"""
    _register_self(client, "switch-admin-1")
    a_id = "switch-admin-1"
    transfer = client.post(
        f"/api/devices/{a_id}/transfers",
        json={"direction": "download", "device_path": "/switch/nsp/a.nsp", "confirmed": True},
        headers=sign_headers(method="POST", path=f"/api/devices/{a_id}/transfers"),
    )
    assert transfer.status_code == 201, transfer.text
    me = client.get("/api/me", headers=sign_headers(path="/api/me"))
    assert me.json()["permissions"]["all_devices"] is True
    assert me.json()["permissions"]["can_write"] is True


def test_self_registered_devices_visible_to_guest_after_grant(client: TestClient) -> None:
    _register_self(client, "switch-self-1")
    grant_path = "/api/devices/switch-self-1/acl"
    client.put(
        grant_path,
        json={"actor_kind": "email", "actor_key": _GUEST, "permissions": [VIEW]},
        headers=sign_headers(method="PUT", path=grant_path),
    )
    listed = client.get("/api/devices", headers=_headers("GET", "/api/devices", _GUEST))
    assert [item["device_id"] for item in listed.json()["items"]] == ["switch-self-1"]
