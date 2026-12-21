from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from tests.conftest import sign_headers


def _signed(method: str, path: str, **extra: str) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers.update(extra)
    return headers


def _register(client: TestClient, device_id: str = "switch-01", **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"device_id": device_id, "hostname": "emu-switch", "firmware": "v28"}
    body.update(extra)
    resp = client.post("/api/devices/register", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_register_issues_token_and_reuses_on_reregister(client: TestClient) -> None:
    first = _register(client)
    assert first["registered"] is True
    token = first["token"]
    assert token and len(token) >= 32

    second = _register(client)
    assert second["registered"] is False
    assert second["token"] is None  # 已存在不回显原 token


def test_pending_requires_device_token(client: TestClient) -> None:
    _register(client)
    no_token = client.get("/api/devices/me/tasks")
    assert no_token.status_code == 401
    bad = client.get("/api/devices/me/tasks", headers={"X-Device-Token": "wrong"})
    assert bad.status_code == 401


def test_dispatch_and_poll_and_report_flow(client: TestClient) -> None:
    reg = _register(client)
    token = reg["token"]

    path = "/api/devices/switch-01/dispatch"
    resp = client.post(
        path,
        json={
            "action": "install",
            "title_id": "010081a00ee62000",
            "title": "Boomerang Fu",
            "nsp_url": "https://box.adep.top/s/token/demo.nsp",
        },
        headers=_signed("POST", path),
    )
    assert resp.status_code == 201, resp.text
    task_id = resp.json()["task"]["id"]

    poll = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token})
    assert poll.status_code == 200
    items = poll.json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == task_id
    assert items[0]["title_id"] == "010081a00ee62000"
    assert items[0]["state"] == "dispatched"

    rep = client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={"state": "installing", "detail": {"step": "writing nca"}},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text
    assert rep.json()["state"] == "installing"

    rep_done = client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={"state": "done", "result_code": 0, "result_msg": "install ok"},
        headers={"X-Device-Token": token},
    )
    assert rep_done.status_code == 200
    assert rep_done.json()["state"] == "done"
    assert rep_done.json()["reported_at"] is not None

    history = client.get("/api/devices/switch-01/tasks", headers=_signed("GET", "/api/devices/switch-01/tasks"))
    assert history.status_code == 200
    assert history.json()["items"][0]["state"] == "done"


def test_task_isolated_per_device(client: TestClient) -> None:
    a = _register(client, "switch-a")
    b = _register(client, "switch-b")

    path = "/api/devices/switch-a/dispatch"
    resp = client.post(
        path,
        json={"action": "install", "nsp_url": "https://box.adep.top/s/x/a.nsp"},
        headers=_signed("POST", path),
    )
    assert resp.status_code == 201

    poll_b = client.get("/api/devices/me/tasks", headers={"X-Device-Token": b["token"]})
    assert poll_b.json()["items"] == []

    # 跨设备回写归属任务 → 404
    task_a = client.get("/api/devices/me/tasks", headers={"X-Device-Token": a["token"]}).json()["items"][0]
    rep = client.post(
        f"/api/devices/me/tasks/{task_a['id']}/report",
        json={"state": "done"},
        headers={"X-Device-Token": b["token"]},
    )
    assert rep.status_code == 404


def test_dispatch_validation(client: TestClient) -> None:
    _register(client, "switch-v")

    # install 缺 nsp_url
    p1 = "/api/devices/switch-v/dispatch"
    r1 = client.post(p1, json={"action": "install"}, headers=_signed("POST", p1))
    assert r1.status_code == 400

    # 非法 action
    r2 = client.post(
        p1,
        json={"action": "delete", "nsp_url": "https://x/y.nsp"},
        headers=_signed("POST", p1),
    )
    assert r2.status_code == 400

    # 非 http(s) 直链
    r3 = client.post(
        p1,
        json={"action": "install", "nsp_url": "ftp://x/y.nsp"},
        headers=_signed("POST", p1),
    )
    assert r3.status_code == 400

    # 未注册设备
    p4 = "/api/devices/nobody/dispatch"
    r4 = client.post(
        p4,
        json={"action": "install", "nsp_url": "https://x/y.nsp"},
        headers=_signed("POST", p4),
    )
    assert r4.status_code == 404


def test_register_validation(client: TestClient) -> None:
    bad = client.post("/api/devices/register", json={"device_id": "bad id!"})
    assert bad.status_code == 400

    no_id = client.post("/api/devices/register", json={"hostname": "x"})
    assert no_id.status_code == 400


def test_admin_lists_devices(client: TestClient) -> None:
    _register(client, "switch-list")
    resp = client.get("/api/devices", headers=_signed("GET", "/api/devices"))
    assert resp.status_code == 200
    assert any(d["device_id"] == "switch-list" for d in resp.json()["items"])
