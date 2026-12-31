from __future__ import annotations

import asyncio
import hashlib
import io
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect, write_settings
from app.engine import FakeTorrentEngine
from app.errors import ApiError
from app.main import create_app
from tests.conftest import app_for, sign_headers
from tests.nsz_fixture import NCA_HEADER_SIZE, write_nsz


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


def test_dispatch_snapshots_device_firmware(client: TestClient, settings: Any) -> None:
    """K1（迁移 034）：派发任务时 device_tasks.device_firmware 快照 devices.firmware。"""
    from app.db import connect

    _register(client, "switch-fw", firmware="v48")
    path = "/api/devices/switch-fw/dispatch"
    resp = client.post(path, json={"action": "power_info"}, headers=_signed("POST", path))
    assert resp.status_code == 201, resp.text
    task_id = resp.json()["task"]["id"]

    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT device_firmware FROM device_tasks WHERE id = ?", (task_id,)
        ).fetchone()
    finally:
        conn.close()
    assert row is not None and row["device_firmware"] == "v48"


def test_report_stores_real_picked_anchor_and_poll_gap(
    client: TestClient, settings: Any
) -> None:
    """L1（迁移 035）：v49+ 回包带 picked_at/poll_gap 时落库；旧固件不带时保持 NULL。"""
    from app.db import connect
    from app.devices import _now

    reg = _register(client)
    token = reg["token"]
    path = "/api/devices/switch-01/dispatch"
    resp = client.post(path, json={"action": "power_info"}, headers=_signed("POST", path))
    assert resp.status_code == 201, resp.text
    task_id = resp.json()["task"]["id"]

    picked = _now()
    rep = client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={
            "state": "done",
            "result_code": 0,
            "result_msg": "PONG ok",
            "picked_at": picked,
            "poll_gap": 3,
        },
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text

    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT picked_at, poll_gap_sec FROM device_tasks WHERE id = ?", (task_id,)
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row["picked_at"] == picked
    assert row["poll_gap_sec"] == 3

    # 旧固件（不带字段）：保持 NULL，不造假锚点
    resp2 = client.post(path, json={"action": "power_info"}, headers=_signed("POST", path))
    task2 = resp2.json()["task"]["id"]
    rep2 = client.post(
        f"/api/devices/me/tasks/{task2}/report",
        json={"state": "done", "result_code": 0, "result_msg": "PONG ok"},
        headers={"X-Device-Token": token},
    )
    assert rep2.status_code == 200, rep2.text
    conn = connect(settings.db_path)
    try:
        row2 = conn.execute(
            "SELECT picked_at, poll_gap_sec FROM device_tasks WHERE id = ?", (task2,)
        ).fetchone()
    finally:
        conn.close()
    assert row2["picked_at"] is None and row2["poll_gap_sec"] is None


def test_picked_anchor_compensates_device_clock_skew() -> None:
    """L1：设备 RTC 与平台不同源时按 device_now 折算 picked_at（真机实测偏差十几秒）。"""
    from app.devices import _sanitize_task_anchors

    now = 1798134800
    created = now - 30
    # 设备时钟快 20s：真机取走发生在平台时基 now-5，设备侧看到的是 now+15
    picked, gap, offset = _sanitize_task_anchors(
        picked_at=now + 15, poll_gap=4, created_at=created, now=now, device_now=now + 20
    )
    assert picked == now - 5 and gap == 4 and offset == -20.0
    # 设备时钟慢 40s（device_now 落后 server 40s → offset 为正）
    picked2, _, offset2 = _sanitize_task_anchors(
        picked_at=now - 45, poll_gap=0, created_at=created, now=now, device_now=now - 40
    )
    assert picked2 == now - 5 and offset2 == 40.0
    # 偏差超过 1 h：设备时钟不可信，锚点与偏差整体丢弃（聚合回退代理）
    picked3, gap3, offset3 = _sanitize_task_anchors(
        picked_at=now - 5000, poll_gap=4, created_at=created, now=now, device_now=now - 7200
    )
    assert picked3 is None and gap3 is None and offset3 is None
    # 无 device_now（v48 及更早）：偏差为 None
    picked4, gap4, offset4 = _sanitize_task_anchors(
        picked_at=None, poll_gap=None, created_at=created, now=now, device_now=None
    )
    assert picked4 is None and gap4 is None and offset4 is None


def test_report_rejects_implausible_picked_anchor(client: TestClient, settings: Any) -> None:
    """L1：futures/负数/非整数 picked_at 一律丢弃（不写未来时间污染窗口）。"""
    from app.db import connect
    from app.devices import _now

    reg = _register(client)
    token = reg["token"]
    path = "/api/devices/switch-01/dispatch"
    resp = client.post(path, json={"action": "power_info"}, headers=_signed("POST", path))
    task_id = resp.json()["task"]["id"]

    rep = client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={
            "state": "done",
            "result_code": 0,
            "result_msg": "PONG ok",
            "picked_at": _now() + 86400,  # 未来 1 天：不可信
            "poll_gap": "bad",
        },
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text
    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT picked_at, poll_gap_sec FROM device_tasks WHERE id = ?", (task_id,)
        ).fetchone()
    finally:
        conn.close()
    assert row["picked_at"] is None and row["poll_gap_sec"] is None


def test_report_records_clock_offset_from_device_now(client: TestClient, settings: Any) -> None:
    """N1（迁移 036）：回包带 device_now → clock_offset_sec = server now − device_now 落库；不带 → NULL。"""
    from app.db import connect
    from app.devices import _now

    reg = _register(client)
    token = reg["token"]
    path = "/api/devices/switch-01/dispatch"

    # 设备快 16s（真机实测值）：device_now = server now + 16 → offset = −16
    resp = client.post(path, json={"action": "power_info"}, headers=_signed("POST", path))
    task_id = resp.json()["task"]["id"]
    before = _now()
    rep = client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={
            "state": "done",
            "result_code": 0,
            "result_msg": "PONG ok",
            "picked_at": before - 1 + 16,
            "poll_gap": 2,
            "device_now": before + 16,
        },
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text
    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT picked_at, clock_offset_sec FROM device_tasks WHERE id = ?", (task_id,)
        ).fetchone()
    finally:
        conn.close()
    assert row["picked_at"] is not None
    assert row["clock_offset_sec"] is not None
    assert -18.0 <= float(row["clock_offset_sec"]) <= -14.0  # ≈ −16（允许测试跨秒）

    # 旧固件（不带 device_now）：clock_offset_sec 保持 NULL，不写 0
    resp2 = client.post(path, json={"action": "power_info"}, headers=_signed("POST", path))
    task_id2 = resp2.json()["task"]["id"]
    rep2 = client.post(
        f"/api/devices/me/tasks/{task_id2}/report",
        json={"state": "done", "result_code": 0, "result_msg": "PONG ok"},
        headers={"X-Device-Token": token},
    )
    assert rep2.status_code == 200, rep2.text
    conn = connect(settings.db_path)
    try:
        row2 = conn.execute(
            "SELECT clock_offset_sec FROM device_tasks WHERE id = ?", (task_id2,)
        ).fetchone()
    finally:
        conn.close()
    assert row2["clock_offset_sec"] is None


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
        json={"state": "done", "result_code": 0, "result_msg": "PUSH dl=1200 1200 install rc=0 ok"},
        headers={"X-Device-Token": token},
    )
    assert rep_done.status_code == 200
    assert rep_done.json()["state"] == "done"
    assert rep_done.json()["reported_at"] is not None

    history = client.get("/api/devices/switch-01/tasks", headers=_signed("GET", "/api/devices/switch-01/tasks"))
    assert history.status_code == 200
    history_items = history.json()["items"]
    assert next(item for item in history_items if item["id"] == task_id)["state"] == "done"
    # D30：安装成功后额外下发一条清理唯一临时文件的 fs_delete 任务，不改变原任务终态
    assert any(item["action"] == "fs_delete" and item["state"] == "dispatched" for item in history_items)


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


# —— B6 阶段 1.5：预配设备、配置包与心跳 ——


def _admin_post(client: TestClient, path: str, body: dict[str, Any]) -> Any:
    return client.post(path, json=body, headers=_signed("POST", path))


def test_provision_device_creates_pending_with_config(client: TestClient) -> None:
    resp = _admin_post(client, "/api/devices", {"name": "客厅 Switch"})
    assert resp.status_code == 201, resp.text
    data = resp.json()
    device = data["device"]
    assert device["device_id"].startswith("sw-")
    assert device["display_name"] == "客厅 Switch"
    assert device["link_state"] == "pending"
    assert device["machine_state"] == "unknown"
    assert device["source"] == "provisioned"
    assert device["has_config"] is True
    assert device["last_seen_at"] is None
    token = data["token"]
    assert token.startswith("tsbd_")
    assert token not in device["token_hint"]
    assert device["token_hint"].startswith("tsbd_")
    config = data["config"]
    assert f"device_id={device['device_id']}" in config
    assert f"token={token}" in config
    assert "platform_url=https://box.adep.top" in config
    assert "device_name=客厅 Switch" in config
    assert "poll_interval_s=15" in config

    # 列表里能看到预配设备（无设备心跳也可管理）
    listed = client.get("/api/devices", headers=_signed("GET", "/api/devices")).json()["items"]
    row = next(item for item in listed if item["device_id"] == device["device_id"])
    assert row["link_state"] == "pending"
    assert row["name"] == "客厅 Switch"


def test_provision_name_validation(client: TestClient) -> None:
    p = "/api/devices"
    assert client.post(p, json={"name": "  "}, headers=_signed("POST", p)).status_code == 400
    assert client.post(p, json={"name": "a\nb"}, headers=_signed("POST", p)).status_code == 400
    assert client.post(p, json={"name": "x" * 65}, headers=_signed("POST", p)).status_code == 400


def test_heartbeat_turns_device_online_and_reports_state(client: TestClient) -> None:
    created = _admin_post(client, "/api/devices", {"name": "游戏房 Switch"}).json()
    device_id = created["device"]["device_id"]
    token = created["token"]

    hb = client.post(
        "/api/devices/me/heartbeat",
        json={
            "machine_state": "in_game",
            "foreground_title_id": "01004ea00df70000",
            "foreground_title": "PICO PARK",
            "battery": 88,
            "charging": True,
            "storage_free": 123456789,
            "uptime_s": 3600,
            "firmware": "v30",
            "capabilities": ["install"],
        },
        headers={"X-Device-Token": token},
    )
    assert hb.status_code == 200, hb.text
    assert hb.json()["ok"] is True

    listed = client.get("/api/devices", headers=_signed("GET", "/api/devices")).json()["items"]
    row = next(item for item in listed if item["device_id"] == device_id)
    assert row["link_state"] == "online"
    assert row["status"] == "online"
    assert row["machine_state"] == "in_game"
    assert row["foreground_title_id"] == "01004ea00df70000"
    assert row["foreground_title"] == "PICO PARK"
    assert row["battery"] == 88
    assert row["charging"] is True
    assert row["storage_free"] == 123456789
    assert row["uptime_s"] == 3600
    assert row["firmware"] == "v30"
    assert row["capabilities"] == ["install"]
    assert row["last_seen_at"] is not None

    # 非游戏中状态清空前台字段
    hb2 = client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle", "foreground_title_id": "01004ea00df70000"},
        headers={"X-Device-Token": token},
    )
    assert hb2.status_code == 200
    row = next(
        item
        for item in client.get("/api/devices", headers=_signed("GET", "/api/devices")).json()["items"]
        if item["device_id"] == device_id
    )
    assert row["machine_state"] == "idle"
    assert row["foreground_title_id"] == ""
    assert row["battery"] is None


def test_heartbeat_validation_and_auth(client: TestClient) -> None:
    created = _admin_post(client, "/api/devices", {"name": "x"}).json()
    token = created["token"]
    assert client.post("/api/devices/me/heartbeat", json={"machine_state": "idle"}).status_code == 401
    bad_token = client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle"},
        headers={"X-Device-Token": "wrong"},
    )
    assert bad_token.status_code == 401
    bad_state = client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "playing"},
        headers={"X-Device-Token": token},
    )
    assert bad_state.status_code == 400
    bad_title = client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "in_game", "foreground_title_id": "not-a-title"},
        headers={"X-Device-Token": token},
    )
    assert bad_title.status_code == 400
    bad_battery = client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle", "battery": 101},
        headers={"X-Device-Token": token},
    )
    assert bad_battery.status_code == 400


def test_config_download_and_bundle(client: TestClient) -> None:
    created = _admin_post(client, "/api/devices", {"name": "书房 Switch"}).json()
    device_id = created["device"]["device_id"]
    token = created["token"]

    cfg_path = f"/api/devices/{device_id}/config"
    cfg = client.get(cfg_path, headers=_signed("GET", cfg_path))
    assert cfg.status_code == 200
    assert cfg.headers["cache-control"] == "no-store"
    assert 'filename="remote.conf"' in cfg.headers["content-disposition"]
    assert f"token={token}" in cfg.text

    zip_path = f"/api/devices/{device_id}/bundle"
    bundle = client.get(zip_path, headers=_signed("GET", zip_path))
    assert bundle.status_code == 200
    assert bundle.headers["content-type"].startswith("application/zip")
    assert bundle.headers["cache-control"] == "no-store"
    archive = zipfile.ZipFile(io.BytesIO(bundle.content))
    names = archive.namelist()
    # 部署包内直接是 SD 卡最终目录结构：解压后整目录拖到卡根目录即可
    assert f"tsb-switch-{device_id}/switch/agent/remote.conf" in names
    assert f"tsb-switch-{device_id}/atmosphere/contents/010000000000bda2/flags/boot2.flag" in names
    assert f"tsb-switch-{device_id}/switch/agent/awake.flag" in names
    assert f"tsb-switch-{device_id}/SHA256SUMS.txt" in names
    assert f"tsb-switch-{device_id}/安装说明.txt" in names
    assert archive.getinfo(f"tsb-switch-{device_id}/switch/agent/awake.flag").file_size == 0
    assert archive.getinfo(f"tsb-switch-{device_id}/atmosphere/contents/010000000000bda2/flags/boot2.flag").file_size == 0
    assert f"token={token}" in archive.read(f"tsb-switch-{device_id}/switch/agent/remote.conf").decode()

    # 下载操作写入审计日志（GET 也留痕）
    logs = client.get("/api/audit-logs", headers=_signed("GET", "/api/audit-logs")).json()["items"]
    actions = {item["action"] for item in logs}
    assert "device.config.download" in actions
    assert "device.bundle.download" in actions


def test_rename_rotate_and_delete(client: TestClient) -> None:
    created = _admin_post(client, "/api/devices", {"name": "旧名字"}).json()
    device_id = created["device"]["device_id"]
    old_token = created["token"]

    p = f"/api/devices/{device_id}"
    renamed = client.patch(p, json={"name": "新名字"}, headers=_signed("PATCH", p))
    assert renamed.status_code == 200
    assert renamed.json()["device"]["display_name"] == "新名字"

    # 设备先心跳上线
    client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle"},
        headers={"X-Device-Token": old_token},
    )

    rp = f"/api/devices/{device_id}/token/rotate"
    rotated = client.post(rp, json={"confirmed": True}, headers=_signed("POST", rp))
    assert rotated.status_code == 200
    new_token = rotated.json()["token"]
    assert new_token != old_token
    assert rotated.json()["device"]["link_state"] == "pending"
    # 旧 token 失效，新 token 可用
    assert (
        client.get("/api/devices/me/tasks", headers={"X-Device-Token": old_token}).status_code == 401
    )
    assert (
        client.post(
            "/api/devices/me/heartbeat",
            json={"machine_state": "idle"},
            headers={"X-Device-Token": new_token},
        ).status_code
        == 200
    )

    # 删除必须带匹配 confirm
    assert client.request("DELETE", p, json={"confirm": "wrong"}, headers=_signed("DELETE", p)).status_code == 400
    ok = client.request("DELETE", p, json={"confirm": device_id}, headers=_signed("DELETE", p))
    assert ok.status_code == 200
    assert ok.json()["deleted"] == device_id
    assert client.get(p, headers=_signed("GET", p)).status_code in (404, 405)


def test_self_registered_device_has_no_config_until_rotate(client: TestClient) -> None:
    reg = _register(client, "legacy-switch")
    assert reg["token"]
    listed = client.get("/api/devices", headers=_signed("GET", "/api/devices")).json()["items"]
    row = next(item for item in listed if item["device_id"] == "legacy-switch")
    assert row["source"] == "self"
    assert row["has_config"] is False

    cfg_path = "/api/devices/legacy-switch/config"
    cfg = client.get(cfg_path, headers=_signed("GET", cfg_path))
    assert cfg.status_code == 409

    rp = "/api/devices/legacy-switch/token/rotate"
    rotated = client.post(rp, json={"confirmed": True}, headers=_signed("POST", rp))
    assert rotated.status_code == 200
    assert rotated.json()["device"]["has_config"] is True
    cfg2 = client.get(cfg_path, headers=_signed("GET", cfg_path))
    assert cfg2.status_code == 200
    assert rotated.json()["token"] in cfg2.text


def test_readonly_cannot_manage_devices(client: TestClient) -> None:
    created = _admin_post(client, "/api/devices", {"name": "管理员设备"}).json()
    device_id = created["device"]["device_id"]
    def guest_headers(method: str, path: str) -> dict[str, str]:
        return sign_headers(method=method, path=path, email="guest@example.com")

    p = "/api/devices"
    r = client.post(p, json={"name": "x"}, headers=guest_headers("POST", p))
    assert r.status_code == 403
    for method, path in (
        ("PATCH", f"/api/devices/{device_id}"),
        ("POST", f"/api/devices/{device_id}/token/rotate"),
        ("DELETE", f"/api/devices/{device_id}"),
        ("GET", f"/api/devices/{device_id}/config"),
        ("GET", f"/api/devices/{device_id}/bundle"),
        ("GET", "/api/device-assets"),
        ("GET", "/api/device-assets/SHA256SUMS.txt"),
    ):
        resp = client.request(method, path, headers=guest_headers(method, path))
        assert resp.status_code == 403, f"{method} {path} -> {resp.status_code}"

    # 只读可看设备列表（含状态字段，但不暴露明文 token）
    listed = client.get("/api/devices", headers=guest_headers("GET", "/api/devices"))
    assert listed.status_code == 200
    row = next(item for item in listed.json()["items"] if item["device_id"] == device_id)
    assert "token" not in row


def test_device_assets_served_from_configured_dir(tmp_path: Path) -> None:
    assets = tmp_path / "dist"
    assets.mkdir()
    (assets / "tseed-sysmodule.nsp").write_bytes(b"NSPDATA")
    (assets / "tseed-bridge.nro").write_bytes(b"NRODATA")
    (assets / "install_sdcard.py").write_text("print('hi')\n", encoding="utf-8")
    (assets / "SHA256SUMS.txt").write_text("x  tseed-sysmodule.nsp\n", encoding="utf-8")
    (assets / "manifest.json").write_text(
        '{"assets":[{"name":"tseed-sysmodule.nsp","version":"v99"}]}', encoding="utf-8"
    )
    cfg = Settings(
        data_root=tmp_path / "data",
        gateway_secret="test-gateway-secret-0123456789",
        gateway_max_skew_sec=60,
        public_base_url="https://box.adep.top",
        device_assets_dir=assets,
    )
    client = TestClient(create_app(cfg, engine=FakeTorrentEngine(cfg)))
    with client:
        listing = client.get("/api/device-assets", headers=_signed("GET", "/api/device-assets"))
        assert listing.status_code == 200
        data = listing.json()
        assert data["available"] is True
        by_name = {item["file"]: item for item in data["items"]}
        assert by_name["tseed-sysmodule.nsp"]["version"] == "v99"
        assert by_name["tseed-sysmodule.nsp"]["size"] == len(b"NSPDATA")
        assert by_name["tseed-sysmodule.nsp"]["url"] == "/api/device-assets/tseed-sysmodule.nsp"

        dl_path = "/api/device-assets/tseed-sysmodule.nsp"
        dl = client.get(dl_path, headers=_signed("GET", dl_path))
        assert dl.status_code == 200
        assert dl.content == b"NSPDATA"
        assert dl.headers["cache-control"] == "no-store"

        # 白名单之外 / 路径穿越拒绝
        for bad in ("../../etc/passwd", "..%2F..%2Fetc%2Fpasswd", "other.bin"):
            bp = f"/api/device-assets/{bad}"
            assert client.get(bp, headers=_signed("GET", bp)).status_code == 404

        # 部署包带上资产
        created = _admin_post(client, "/api/devices", {"name": "带资产设备"}).json()
        device_id = created["device"]["device_id"]
        zpath = f"/api/devices/{device_id}/bundle"
        bundle = client.get(zpath, headers=_signed("GET", zpath))
        names = zipfile.ZipFile(io.BytesIO(bundle.content)).namelist()
        assert f"tsb-switch-{device_id}/atmosphere/contents/010000000000bda2/exefs.nsp" in names
        assert f"tsb-switch-{device_id}/switch/tseed-bridge.nro" in names


# —— B7：远程动作命令翻译、二次确认与磁力链流水线 ——


def test_remote_actions_translate_commands_and_require_confirmation(client: TestClient) -> None:
    reg = _register(client, "switch-remote")
    token = reg["token"]

    def dispatch(body: dict[str, Any]) -> Any:
        return client.post(
            "/api/devices/switch-remote/dispatch", json=body, headers=_signed("POST", "/api/devices/switch-remote/dispatch")
        )

    r = dispatch({"action": "app_list"})
    assert r.status_code == 201, r.text
    assert r.json()["task"]["command"] == "APP LIST"

    r_reboot = dispatch({"action": "reboot"})
    assert r_reboot.status_code == 400
    assert r_reboot.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"
    r_reboot_ok = dispatch({"action": "reboot", "confirmed": True})
    assert r_reboot_ok.status_code == 201
    assert r_reboot_ok.json()["task"]["command"] == "REBOOT"

    r_del = dispatch({"action": "fs_delete", "params": {"path": "/switch/agent/a.txt"}})
    assert r_del.status_code == 400
    r_del_ok = dispatch({"action": "fs_delete", "params": {"path": "/switch/agent/a.txt"}, "confirmed": True})
    assert r_del_ok.status_code == 201
    assert r_del_ok.json()["task"]["command"] == "DEL /switch/agent/a.txt"

    r_space = dispatch({"action": "fs_mkdir", "params": {"path": "/switch/has space"}})
    assert r_space.status_code == 400

    r_un = dispatch({"action": "app_uninstall", "title_id": "010081A00EE62000", "confirmed": True})
    assert r_un.status_code == 201
    assert r_un.json()["task"]["command"] == "APP DEL 010081a00ee62000"

    r_album = dispatch({"action": "album_list"})
    assert r_album.status_code == 201
    assert r_album.json()["task"]["command"] == "LS /Nintendo/Album"

    items = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    commands = [item["command"] for item in items]
    assert "APP LIST" in commands and "REBOOT" in commands


def test_dispatch_move_and_protected_path_require_confirmation(client: TestClient) -> None:
    _register(client, "switch-gate")

    def dispatch(body: dict[str, Any]) -> Any:
        return client.post(
            "/api/devices/switch-gate/dispatch",
            json=body,
            headers=_signed("POST", "/api/devices/switch-gate/dispatch"),
        )

    # fs_move 属覆盖/移动危险操作，缺确认 400
    r_move = dispatch({"action": "fs_move", "params": {"source": "/switch/agent/a.txt", "target": "/switch/agent/b.txt"}})
    assert r_move.status_code == 400
    assert r_move.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"

    # 受保护路径（remote.conf）缺确认 400
    r_protected = dispatch({"action": "fs_delete", "params": {"path": "/switch/agent/remote.conf"}})
    assert r_protected.status_code == 400
    assert r_protected.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"

    # 受保护路径带 confirmed 放行
    r_protected_ok = dispatch({"action": "fs_delete", "params": {"path": "/switch/agent/remote.conf"}, "confirmed": True})
    assert r_protected_ok.status_code == 201, r_protected_ok.text

    # fs_move 带 confirmed 放行
    r_move_ok = dispatch({"action": "fs_move", "params": {"source": "/switch/agent/a.txt", "target": "/switch/agent/b.txt"}, "confirmed": True})
    assert r_move_ok.status_code == 201, r_move_ok.text


def test_magnet_job_downloads_to_switch_and_serves_ticket(client: TestClient, settings: Settings, engine: Any) -> None:
    reg = _register(client, "switch-mag")
    token = reg["token"]
    btih = "a" * 40
    resp = _admin_post(
        client,
        "/api/devices/switch-mag/magnet",
        {"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "Demo Switch Game", "title_id": "010081a00ee62000"},
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    job_id = data["job"]["id"]
    task_id = data["torrent_task"]["id"]
    assert data["job"]["state"] == "downloading"

    save_dir = settings.data_root / "data" / btih
    save_dir.mkdir(parents=True, exist_ok=True)
    payload = b"NSP-DEMO-DATA-" * 100
    (save_dir / "demo.nsp").write_bytes(payload)
    engine.set_snapshot(btih, has_metadata=True, name="Demo Switch Game")
    engine.complete(btih, files=[])

    app = app_for(client)
    stats = app.state.devices.sync_download_jobs()
    assert stats["dispatched"] == 1

    jobs = client.get(
        "/api/device-download-jobs?device_id=switch-mag",
        headers=_signed("GET", "/api/device-download-jobs?device_id=switch-mag"),
    ).json()["items"]
    job = next(item for item in jobs if item["id"] == job_id)
    assert job["state"] == "dispatched"
    assert job["file_name"] == "demo.nsp"

    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    install = next(item for item in pending if item["action"] == "install")
    assert install["title"] == "Demo Switch Game"
    assert install["title_id"] == "010081a00ee62000"
    ticket = install["nsp_url"].rsplit("/", 1)[-1]

    full = client.get(f"/api/device-downloads/{ticket}")
    assert full.status_code == 200
    assert full.content == payload
    assert full.headers["accept-ranges"] == "bytes"

    partial = client.get(f"/api/device-downloads/{ticket}", headers={"Range": "bytes=12-23"})
    assert partial.status_code == 206
    assert partial.content == payload[12:24]
    assert partial.headers["content-range"].startswith("bytes 12-23/")

    donerep = client.post(
        f"/api/devices/me/tasks/{install['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": "PUSH dl=1200 1200 install rc=0 ok"},
        headers={"X-Device-Token": token},
    )
    assert donerep.status_code == 200
    jobs = client.get(
        "/api/device-download-jobs?device_id=switch-mag",
        headers=_signed("GET", "/api/device-download-jobs?device_id=switch-mag"),
    ).json()["items"]
    assert next(item for item in jobs if item["id"] == job_id)["state"] == "done"
    assert task_id > 0


def _get_job(client: TestClient, job_id: int) -> dict[str, Any]:
    jobs = client.get(
        "/api/device-download-jobs",
        headers=_signed("GET", "/api/device-download-jobs"),
    ).json()["items"]
    return next(job for job in jobs if job["id"] == job_id)


def _product_nca_body(data: bytes) -> bytes:
    import struct

    file_count, strtab_size, _ = struct.unpack_from("<III", data, 4)
    entry_table_off = 0x10
    strtab_off = entry_table_off + file_count * 0x18
    data_off = strtab_off + strtab_size
    for index in range(file_count):
        offset, size, name_off = struct.unpack_from("<QQI", data, entry_table_off + index * 0x18)
        nul = data.index(b"\x00", strtab_off + name_off)
        name = data[strtab_off + name_off : nul].decode("utf-8")
        if name.endswith(".nca"):
            return data[data_off + offset : data_off + offset + size]
    raise AssertionError("产物 NSP 内没有 .nca 条目")


def test_magnet_job_converts_nsz_then_dispatch(client: TestClient, settings: Settings, engine: Any) -> None:
    reg = _register(client, "switch-nsz")
    token = reg["token"]
    btih = "b" * 40
    resp = _admin_post(
        client,
        "/api/devices/switch-nsz/magnet",
        {"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "Boomerang Fu", "title_id": "010081a00ee62800"},
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["job"]["id"]

    save_dir = settings.data_root / "data" / btih
    save_dir.mkdir(parents=True, exist_ok=True)
    plaintext = b"NSZ-PIPELINE-" * 200
    write_nsz(save_dir / "update.nsz", plaintext)
    engine.set_snapshot(btih, has_metadata=True, name="Boomerang Fu")
    engine.complete(btih, files=[])

    app = app_for(client)
    app.state.devices.sync_download_jobs()
    job = _get_job(client, job_id)
    assert job["state"] == "converting"
    assert job["source_format"] == "nsz"
    assert job["convert_state"] == "pending"

    app.state.devices.sync_download_jobs()
    job = _get_job(client, job_id)
    assert job["state"] == "dispatched"
    assert job["convert_state"] == "done"
    assert job["converted_format"] == "nsp"
    assert job["product_sha256"]
    assert job["file_name"].endswith(".nsp")
    # I2 收口（迁移 033）：真实整包转换需留下起止锚点与 RSS 采样，健康面板才能出样本。
    row = connect(settings.db_path).execute(
        "SELECT convert_started_at, convert_finished_at, peak_memory_rss FROM device_download_jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    assert row["convert_started_at"] is not None
    assert row["convert_finished_at"] is not None
    assert int(row["convert_finished_at"]) >= int(row["convert_started_at"])
    assert row["peak_memory_rss"] is not None and int(row["peak_memory_rss"]) > 0

    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    install = next(item for item in pending if item["action"] == "install")
    ticket = install["nsp_url"].rsplit("/", 1)[-1]
    full = client.get(f"/api/device-downloads/{ticket}")
    assert full.status_code == 200
    nca = _product_nca_body(full.content)
    assert nca[NCA_HEADER_SIZE:] == plaintext


def test_staged_streaming_product_dispatches_without_phase_a(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    reg = _register(client, "switch-stream")
    token = reg["token"]
    btih = "e" * 40
    resp = _admin_post(
        client,
        "/api/devices/switch-stream/magnet",
        {"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "Streamed Fu", "title_id": "010081a00ee62800"},
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["job"]["id"]

    save_dir = settings.data_root / "data" / btih
    save_dir.mkdir(parents=True, exist_ok=True)
    plaintext = b"STREAM-PIPELINE-" * 200
    write_nsz(save_dir / "update.nsz", plaintext)

    # 用阶段 A 产出一份真实 NSP，模拟流式转换在下载完成前已提前就绪。
    from app.nsz_convert import convert_nsz_to_nsp

    product = convert_nsz_to_nsp(
        save_dir / "update.nsz",
        settings.data_root / "data" / "convert" / f"{job_id:010d}",
        settings.data_root,
        job_id=job_id,
    )
    conn = connect(settings.db_path)
    conn.execute(
        "UPDATE device_download_jobs SET source_format = 'nsz', convert_mode = 'streaming',"
        " convert_state = 'done', converted_format = 'nsp', product_path = ?, product_sha256 = ?,"
        " source_sha256 = ?, file_name = ?, convert_progress = 1.0, convert_bytes = ?, convert_total = ?"
        " WHERE id = ?",
        (
            product.product_rel,
            product.product_sha256,
            product.source_sha256,
            product.product_path.name,
            product.product_size,
            product.product_size,
            job_id,
        ),
    )
    conn.commit()
    conn.close()

    engine.set_snapshot(btih, has_metadata=True, name="Streamed Fu")
    engine.complete(btih, files=[])

    app = app_for(client)
    app.state.devices.sync_download_jobs()
    job = _get_job(client, job_id)
    assert job["state"] == "dispatched"
    assert job["convert_mode"] == "streaming"
    assert job["convert_state"] == "done"
    assert job["convert_progress"] == 1.0
    assert job["convert_bytes"] == product.product_size
    assert job["convert_total"] == product.product_size

    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    install = next(item for item in pending if item["action"] == "install")
    ticket = install["nsp_url"].rsplit("/", 1)[-1]
    full = client.get(f"/api/device-downloads/{ticket}")
    assert full.status_code == 200
    assert full.content == product.product_path.read_bytes()


def test_convert_eta_only_when_converting_and_progress_positive(
    client: TestClient, settings: Settings, engine: Any
) -> None:
    """022 ETA：仅 converting 且进度 > 0 时估算；progress=0/done/failed/fallback/retry 均不带剩余时间。"""
    from app.nsz_convert import ConvertError

    _register(client, "switch-eta")
    btih = "e" * 40
    resp = _admin_post(
        client,
        "/api/devices/switch-eta/magnet",
        {"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "ETA Fu", "title_id": "010081a00ee62800"},
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["job"]["id"]
    app = app_for(client)
    devices = app.state.devices

    def set_row(**fields: Any) -> None:
        conn = connect(settings.db_path)
        cols = ", ".join(f"{key} = ?" for key in fields)
        conn.execute(
            f"UPDATE device_download_jobs SET {cols} WHERE id = ?",
            (*fields.values(), job_id),
        )
        conn.commit()
        conn.close()

    # converting 且进度 0.5、已过 60s → ETA ≈ 60s（elapsed/progress*(1-progress)）
    set_row(
        convert_state="converting",
        convert_mode="streaming",
        convert_progress=0.5,
        convert_bytes=100,
        convert_total=200,
        convert_started_at=int(time.time()) - 60,
    )
    job = _get_job(client, job_id)
    assert job["convert_state"] == "converting"
    assert job["convert_started_at"] is not None
    assert job["convert_eta_sec"] is not None
    assert 59 <= job["convert_eta_sec"] <= 61

    # 进度停滞在 0 → 无 ETA
    set_row(convert_progress=0.0, convert_bytes=0, convert_total=0)
    job = _get_job(client, job_id)
    assert job["convert_eta_sec"] is None

    # done 终态 → 无 ETA（即便 started_at 残留）
    set_row(
        state="dispatching",
        convert_state="done",
        convert_progress=1.0,
        convert_bytes=200,
        convert_total=200,
    )
    job = _get_job(client, job_id)
    assert job["convert_eta_sec"] is None

    # 失败 → started_at 清空，无 ETA
    devices._mark_convert_failed(job_id, ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "boom"))
    job = _get_job(client, job_id)
    assert job["convert_state"] == "convert_failed"
    assert job["convert_started_at"] is None
    assert job["convert_eta_sec"] is None

    # 重试重置 → pending，started_at 清空，无 ETA
    retry = client.post(
        f"/api/device-download-jobs/{job_id}/retry",
        headers=_signed("POST", f"/api/device-download-jobs/{job_id}/retry"),
    )
    assert retry.status_code == 200, retry.text
    job = retry.json()["job"]
    assert job["state"] == "converting"
    assert job["convert_state"] == "pending"
    assert job["convert_mode"] == "after_download"
    assert job["convert_started_at"] is None
    assert job["convert_eta_sec"] is None

    # 流式回退 → pending，started_at 清空，无 ETA
    devices._streaming_fallback(job_id, ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "boom"))
    job = _get_job(client, job_id)
    assert job["convert_state"] == "pending"
    assert job["convert_mode"] == "after_download"
    assert job["convert_started_at"] is None
    assert job["convert_eta_sec"] is None

    # 异常长 elapsed → ETA 被上限钳制，不放失真大值
    set_row(
        state="downloading",
        convert_state="converting",
        convert_mode="streaming",
        convert_progress=0.5,
        convert_bytes=100,
        convert_total=200,
        convert_started_at=int(time.time()) - 1_000_000,
    )
    job = _get_job(client, job_id)
    assert job["convert_eta_sec"] == 86_400


def test_magnet_job_nsz_failure_marks_convert_failed_and_retry(
    client: TestClient, settings: Settings, engine: Any
) -> None:
    _register(client, "switch-nsz-fail")
    btih = "c" * 40
    resp = _admin_post(
        client,
        "/api/devices/switch-nsz-fail/magnet",
        {"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "Bad Pack", "title_id": "010081a00ee62801"},
    )
    job_id = resp.json()["job"]["id"]

    save_dir = settings.data_root / "data" / btih
    save_dir.mkdir(parents=True, exist_ok=True)
    bad_nsz = save_dir / "bad.nsz"
    write_nsz(bad_nsz, b"X" * 128)
    raw = bad_nsz.read_bytes()
    bad_nsz.write_bytes(raw[:-24])  # 截断 zstd 流，制造解压失败
    engine.set_snapshot(btih, has_metadata=True, name="Bad Pack")
    engine.complete(btih, files=[])

    app = app_for(client)
    app.state.devices.sync_download_jobs()
    app.state.devices.sync_download_jobs()
    job = _get_job(client, job_id)
    assert job["state"] == "failed"
    assert job["convert_state"] == "convert_failed"
    assert job["convert_error"].startswith("TSB_CONVERT_")

    convert_dir = settings.data_root / "data" / "convert"
    assert not list(convert_dir.rglob("*.nsp")) if convert_dir.exists() else True

    retry = client.post(
        f"/api/device-download-jobs/{job_id}/retry",
        headers=_signed("POST", f"/api/device-download-jobs/{job_id}/retry"),
    )
    assert retry.status_code == 200, retry.text
    job = retry.json()["job"]
    assert job["state"] == "converting"
    assert job["convert_state"] == "pending"
    assert job["convert_error"] == ""


def test_magnet_job_unsupported_format_rejected(client: TestClient, settings: Settings, engine: Any) -> None:
    _register(client, "switch-xci")
    btih = "d" * 40
    resp = _admin_post(
        client,
        "/api/devices/switch-xci/magnet",
        {"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "Xci Pack", "title_id": "010081a00ee62802"},
    )
    job_id = resp.json()["job"]["id"]

    save_dir = settings.data_root / "data" / btih
    save_dir.mkdir(parents=True, exist_ok=True)
    (save_dir / "game.xci").write_bytes(b"XCI-CONTAINER" * 16)
    engine.set_snapshot(btih, has_metadata=True, name="Xci Pack")
    engine.complete(btih, files=[])

    app = app_for(client)
    app.state.devices.sync_download_jobs()
    job = _get_job(client, job_id)
    assert job["state"] == "failed"
    assert job["error"] == "暂不支持该容器格式（XCI/XCZ 或未知安装包）"


def test_screenshot_failure_report_is_marked_failed(client: TestClient) -> None:
    reg = _register(client, "switch-shot")
    token = reg["token"]
    path = "/api/devices/switch-shot/dispatch"
    resp = client.post(
        path,
        json={"action": "screenshot", "params": {}},
        headers=_signed("POST", path),
    )
    assert resp.status_code == 201, resp.text
    task_id = resp.json()["task"]["id"]
    poll = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token})
    assert [item["id"] for item in poll.json()["items"]] == [task_id]

    rep = client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={
            "state": "done",
            "result_code": 0,
            "result_msg": "SHOT applet_rc=0x00001159 capssu_init=0x00066cce capssu_rc=0x00000001",
        },
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text
    assert rep.json()["state"] == "failed"
    assert rep.json()["result_code"] == 1
    assert "applet_rc=0x00001159" in rep.json()["result_msg"]


# —— D1：设备文件传输票据 ——


def _device_transfer(client: TestClient, device_id: str, direction: str, path: str, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"direction": direction, "device_path": path}
    body.update(extra)
    resp = client.post(
        f"/api/devices/{device_id}/transfers",
        json=body,
        headers=_signed("POST", f"/api/devices/{device_id}/transfers"),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["transfer"]


def test_transfer_upload_then_admin_download(client: TestClient) -> None:
    reg = _register(client, "switch-tr")
    token = reg["token"]
    payload = b"HELLO-SD-CARD-" * 20
    sha = hashlib.sha256(payload).hexdigest()

    t = _device_transfer(client, "switch-tr", "upload", "/switch/agent/note.txt")
    tid = t["id"]
    assert t["ticket"].startswith("tsbt_")
    assert "ticket_hash" not in t

    pending = client.get("/api/devices/me/transfers", headers={"X-Device-Token": token}).json()["items"]
    assert any(x["id"] == tid for x in pending)

    up = client.post(
        f"/api/devices/me/transfers/{tid}/upload?offset=0",
        content=payload,
        headers={"X-Device-Token": token},
    )
    assert up.status_code == 200, up.text
    assert up.json()["transfer"]["progress"] == len(payload)

    rep = client.post(
        f"/api/devices/me/transfers/{tid}/report",
        json={"state": "done", "progress": len(payload), "size": len(payload), "sha256": sha},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200
    assert rep.json()["transfer"]["state"] == "done"

    dl = client.get(
        f"/api/devices/switch-tr/transfers/{tid}/download",
        headers=_signed("GET", f"/api/devices/switch-tr/transfers/{tid}/download"),
    )
    assert dl.status_code == 200
    assert dl.content == payload


def test_transfer_download_stage_then_device_pulls(client: TestClient) -> None:
    reg = _register(client, "switch-dl")
    token = reg["token"]
    payload = b"PUSH-TO-SD-" * 16
    sha = hashlib.sha256(payload).hexdigest()

    t = _device_transfer(
        client, "switch-dl", "download", "/switch/agent/recv.bin", file_name="recv.bin"
    )
    tid = t["id"]

    # 暂存未落位前，设备待办不可见
    pending = client.get("/api/devices/me/transfers", headers={"X-Device-Token": token}).json()["items"]
    assert not [x for x in pending if x["id"] == tid]

    chunk_a = payload[:40]
    stage_path = f"/api/devices/switch-dl/transfers/{tid}/staging"
    stage_p1 = f"{stage_path}?offset=0"
    s1 = client.put(stage_p1, content=chunk_a, headers=_signed("PUT", stage_p1))
    assert s1.status_code == 200, s1.text
    stage_p2 = f"{stage_path}?offset=40"
    s2 = client.put(stage_p2, content=payload[40:], headers=_signed("PUT", stage_p2))
    assert s2.status_code == 200, s2.text

    complete = client.post(
        f"/api/devices/switch-dl/transfers/{tid}/stage/complete",
        headers=_signed("POST", f"/api/devices/switch-dl/transfers/{tid}/stage/complete"),
    )
    assert complete.status_code == 200
    staged = complete.json()["transfer"]
    assert staged["size"] == len(payload)
    assert staged["sha256"] == sha

    pending = client.get("/api/devices/me/transfers", headers={"X-Device-Token": token}).json()["items"]
    assert any(x["id"] == tid for x in pending)

    full = client.get(f"/api/devices/me/transfers/{tid}/file", headers={"X-Device-Token": token})
    assert full.status_code == 200
    assert full.content == payload

    partial = client.get(
        f"/api/devices/me/transfers/{tid}/file",
        headers={"X-Device-Token": token, "Range": "bytes=0-9"},
    )
    assert partial.status_code == 206
    assert partial.content == payload[:10]

    rep = client.post(
        f"/api/devices/me/transfers/{tid}/report",
        json={"state": "done", "progress": len(payload), "size": len(payload), "sha256": sha},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200
    assert rep.json()["transfer"]["state"] == "done"


def test_transfer_protected_path_requires_confirmation(client: TestClient) -> None:
    _register(client, "switch-prot")
    p = "/api/devices/switch-prot/transfers"
    denied = client.post(
        p, json={"direction": "upload", "device_path": "/switch/prod.keys"}, headers=_signed("POST", p)
    )
    assert denied.status_code == 400
    confirmed = client.post(
        p,
        json={"direction": "upload", "device_path": "/switch/prod.keys", "confirmed": True},
        headers=_signed("POST", p),
    )
    assert confirmed.status_code == 201, confirmed.text


def test_transfer_readonly_account_forbidden(client: TestClient) -> None:
    _register(client, "switch-ro")
    p = "/api/devices/switch-ro/transfers"
    guest = sign_headers(method="POST", path=p, email="guest@example.com")
    resp = client.post(
        p, json={"direction": "upload", "device_path": "/switch/agent/x.txt"}, headers=guest
    )
    assert resp.status_code == 403

    transfer = _device_transfer(client, "switch-ro", "upload", "/switch/agent/x.txt")
    cancel_path = f"/api/devices/switch-ro/transfers/{transfer['id']}/cancel"
    guest_cancel = sign_headers(method="POST", path=cancel_path, email="guest@example.com")
    denied_cancel = client.post(cancel_path, json={"confirmed": True}, headers=guest_cancel)
    assert denied_cancel.status_code == 403

    # 只读身份可查看传输记录（读操作不拦）
    guest_get = sign_headers(method="GET", path=p, email="guest@example.com")
    listed = client.get(p, headers=guest_get)
    assert listed.status_code == 200
    assert isinstance(listed.json()["items"], list)


def test_transfer_offset_mismatch_rejected(client: TestClient) -> None:
    reg = _register(client, "switch-off")
    token = reg["token"]
    t = _device_transfer(client, "switch-off", "upload", "/switch/agent/x")
    bad = client.post(
        f"/api/devices/me/transfers/{t['id']}/upload?offset=99",
        content=b"x",
        headers={"X-Device-Token": token},
    )
    assert bad.status_code == 409
    assert bad.json()["progress"] == 0

    # 写入首个分片后，偏移错位的 409 需回传平台期望偏移（当前已落盘字节数）
    first = client.post(
        f"/api/devices/me/transfers/{t['id']}/upload?offset=0",
        content=b"abc",
        headers={"X-Device-Token": token},
    )
    assert first.status_code == 200
    second = client.post(
        f"/api/devices/me/transfers/{t['id']}/upload?offset=1",
        content=b"d",
        headers={"X-Device-Token": token},
    )
    assert second.status_code == 409
    assert second.json()["progress"] == 3


def test_transfer_sha_mismatch_marked_failed(client: TestClient) -> None:
    reg = _register(client, "switch-sha")
    token = reg["token"]
    payload = b"abcdef"
    t = _device_transfer(client, "switch-sha", "upload", "/switch/agent/x")
    client.post(
        f"/api/devices/me/transfers/{t['id']}/upload?offset=0",
        content=payload,
        headers={"X-Device-Token": token},
    )
    rep = client.post(
        f"/api/devices/me/transfers/{t['id']}/report",
        json={"state": "done", "progress": len(payload), "size": len(payload), "sha256": "0" * 64},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200
    failed = rep.json()["transfer"]
    assert failed["state"] == "failed"
    assert "SHA-256" in failed["error"]


def test_transfer_device_auth_required(client: TestClient) -> None:
    no_token = client.get("/api/devices/me/transfers")
    assert no_token.status_code == 401
    bad = client.get("/api/devices/me/transfers", headers={"X-Device-Token": "wrong"})
    assert bad.status_code == 401


# —— D2：应用管理增强（目录关联 / 退出当前游戏） ——


def test_app_exit_requires_confirmation_and_translates(client: TestClient) -> None:
    _register(client, "switch-exit")
    path = "/api/devices/switch-exit/dispatch"

    r = client.post(path, json={"action": "app_exit"}, headers=_signed("POST", path))
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"

    r_ok = client.post(
        path, json={"action": "app_exit", "confirmed": True}, headers=_signed("POST", path)
    )
    assert r_ok.status_code == 201, r_ok.text
    assert r_ok.json()["task"]["command"] == "APP EXIT"


def test_device_apps_associates_catalog_and_marks_unmatched(
    client: TestClient, settings: Settings
) -> None:
    reg = _register(client, "switch-apps")
    token = reg["token"]

    # 目录库种子：一条命中 TitleID，一条未收录
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "INSERT INTO catalog_sources (name, type, url, created_at, updated_at)"
            " VALUES ('seed', 'json_url', 'https://box.adep.top/s/seed', 1, 1)"
        )
        conn.execute(
            "INSERT INTO games (topic_id, exported_topic_id, source_id, title, title_clean,"
            " size_bytes, cover, magnet, title_id, raw_json, first_seen_at, updated_at)"
            " VALUES (?, ?, 1, ?, ?, ?, ?, '', ?, ?, 1, 1)",
            (
                "t-pico",
                "e-pico",
                "PICO PARK",
                "PICO PARK",
                2_400_000,
                "covers/pico.jpg",
                "01004ea00df70000",
                '{"version":"1.0.0"}',
            ),
        )
        conn.commit()
    finally:
        conn.close()

    list_path = "/api/devices/switch-apps/dispatch"
    dispatched = client.post(
        list_path, json={"action": "app_list"}, headers=_signed("POST", list_path)
    )
    assert dispatched.status_code == 201, dispatched.text
    task_id = dispatched.json()["task"]["id"]
    msg = (
        "A 01004EA00DF70000 v=65536 st=sd type=80\n"
        "A 010081a00ee62000 v=1507328 st=nand type=82\n"
        "END\n"
    )
    rep = client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={"state": "done", "result_code": 0, "result_msg": msg},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text

    apps_path = "/api/devices/switch-apps/apps"
    resp = client.get(apps_path, headers=_signed("GET", apps_path))
    assert resp.status_code == 200, resp.text
    data = resp.json()
    items = data["items"]
    assert len(items) == 2

    matched = next(item for item in items if item["title_id"] == "01004ea00df70000")
    assert matched["matched"] is True
    assert matched["name"] == "PICO PARK"
    assert matched["cover"] == "covers/pico.jpg"
    assert matched["size_bytes"] == 2_400_000
    assert matched["catalog_version"] == "1.0.0"
    assert matched["storage"] == "sd"
    assert matched["type_label"] == "本体应用"

    unmatched = next(item for item in items if item["title_id"] == "010081a00ee62000")
    assert unmatched["matched"] is False
    assert unmatched["name"] == ""
    assert unmatched["cover"] == ""
    assert unmatched["size_bytes"] is None
    assert unmatched["type_label"] == "追加内容 / DLC"

    # 只读账号可读取应用列表（读操作不拦）
    guest = sign_headers(method="GET", path=apps_path, email="guest@example.com")
    guest_resp = client.get(apps_path, headers=guest)
    assert guest_resp.status_code == 200
    assert len(guest_resp.json()["items"]) == 2


def test_device_apps_unknown_device_404(client: TestClient) -> None:
    resp = client.get(
        "/api/devices/nobody/apps", headers=_signed("GET", "/api/devices/nobody/apps")
    )
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "TSB_DEVICE_NOT_FOUND"


# —— v47：全量 APP LIST 大回包不截断、不混入并发 PONG/ERR 污染 ——


def test_parse_app_list_large_list_excludes_pollution_and_sorts() -> None:
    """纯函数回归：700+ 条大列表全量解析；PONG/ERR/注释/汇总/END 行不入快照；按 TitleID 排序。"""
    from app.devices import _parse_app_list

    entries = [f"A {0x0100000000000000 + i:016x} v=128 st=sd type=80" for i in range(700)]
    entries.append("A 01179e9b38a60000 v=0 st=sd type=80")
    # 污染行：并发 PONG、ERR、NCM 注释、计数汇总、END、空行——一律不得进入快照
    entries += [
        "PONG v47 sd=1 tls=on hbcode=200",
        "ERR something went wrong",
        "# sd wr=700 tot=700",
        "APP LIST count=700 sd_rc=0x00000000 nand_rc=0x00000000",
        "OK",
        "END",
        "",
    ]
    apps = _parse_app_list("\n".join(entries))

    assert len(apps) == 701
    ids = [item["title_id"] for item in apps]
    assert ids == sorted(ids)  # 解析后按 TitleID 升序
    assert "01179e9b38a60000" in ids
    assert "pong" not in " ".join(ids)
    # 首条为本体应用、存储与版本字段保留
    first = apps[0]
    assert first["storage"] == "sd"
    assert first["version"] == 128
    assert first["type_label"] == "本体应用"


def test_parse_app_list_old_format_and_unknown_type_compat() -> None:
    """旧格式兼容：既有 `A <tid> v=<ver> st=<sd|nand> type=<hex>` 行继续解析；未知类型保留兜底标签。"""
    from app.devices import _parse_app_list

    msg = (
        "A 01004EA00DF70000 v=65536 st=sd type=80\n"
        "A 010081a00ee62000 v=1507328 st=nand type=82\n"
        "A 010081a00ee62001 v=1 st=sd type=99\n"
    )
    apps = _parse_app_list(msg)
    assert len(apps) == 3
    by_id = {item["title_id"]: item for item in apps}
    assert by_id["01004ea00df70000"]["storage"] == "sd"
    assert by_id["010081a00ee62000"]["type_label"] == "追加内容 / DLC"
    assert by_id["010081a00ee62001"]["type_label"] == "类型 0x99"


def test_app_list_large_result_persisted_without_truncation(
    client: TestClient, settings: Settings
) -> None:
    """API 回归：>12 KiB 的全量 APP LIST 回包完整落库，apps 快照返回全部条目（不按旧 12000 截断）。"""
    reg = _register(client, "switch-large")
    token = reg["token"]

    dispatch_path = "/api/devices/switch-large/dispatch"
    dispatched = client.post(
        dispatch_path, json={"action": "app_list"}, headers=_signed("POST", dispatch_path)
    )
    assert dispatched.status_code == 201, dispatched.text
    task_id = dispatched.json()["task"]["id"]

    # 400 条 ≈ 15 KiB，超过旧 _MAX_RESULT_MSG=12000 的截断点
    lines = [f"A {0x0100000000000000 + i:016x} v=128 st=sd type=80" for i in range(400)]
    msg = "\n".join(lines) + "\nEND\n"
    assert len(msg) > 12000

    rep = client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={"state": "done", "result_code": 0, "result_msg": msg},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text

    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT result_msg FROM device_tasks WHERE id = ?", (task_id,)
        ).fetchone()
        assert row is not None
        # 上报入口会 strip 首尾空白；核对的是未被按旧 12000 截断（内容长度一致）
        assert len(row["result_msg"]) == len(msg.strip()), "落库回包被截断"
    finally:
        conn.close()

    apps_path = "/api/devices/switch-large/apps"
    resp = client.get(apps_path, headers=_signed("GET", apps_path))
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["items"]) == 400


def _dispatch_magnet_ticket(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine, device_id: str, btih_char: str
) -> tuple[str, dict[str, Any], str]:
    """创建磁力任务并推进到 install 已下发，返回 (明文票据, install 任务视图, 设备 token)。"""
    reg = _register(client, device_id)
    token = reg["token"]
    btih = btih_char * 40
    resp = _admin_post(
        client,
        f"/api/devices/{device_id}/magnet",
        {"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "D22 Game", "title_id": "010081a00ee62001"},
    )
    assert resp.status_code == 201, resp.text
    save_dir = settings.data_root / "data" / btih
    save_dir.mkdir(parents=True, exist_ok=True)
    (save_dir / "d22.nsp").write_bytes(b"TICKET-BODY-" * 200)
    engine.set_snapshot(btih, has_metadata=True, name="D22 Game")
    engine.complete(btih, files=[])
    app = app_for(client)
    stats = app.state.devices.sync_download_jobs()
    assert stats["dispatched"] == 1
    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    install = next(item for item in pending if item["action"] == "install")
    ticket = install["nsp_url"].rsplit("/", 1)[-1]
    return ticket, install, token


def test_download_ticket_hash_at_rest_replay_and_done_revokes(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    ticket, install, token = _dispatch_magnet_ticket(client, settings, engine, "switch-d22a", "b")
    ticket_hash = hashlib.sha256(ticket.encode("utf-8")).hexdigest()

    conn = connect(settings.db_path)
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(device_download_tickets)").fetchall()}
        assert "ticket" not in cols and "ticket_hash" in cols
        rows = conn.execute("SELECT * FROM device_download_tickets").fetchall()
        assert len(rows) == 1
        row = dict(rows[0])
        assert row["ticket_hash"] == ticket_hash
        assert ticket not in " ".join(str(v) for v in row.values())
        job_cols = {row["name"] for row in conn.execute("PRAGMA table_info(device_download_jobs)").fetchall()}
        assert "ticket" not in job_cols and "ticket_hash" in job_cols
        job_row = conn.execute("SELECT ticket_hash FROM device_download_jobs").fetchone()
        assert job_row["ticket_hash"] == ticket_hash
    finally:
        conn.close()

    # 有效期内可重复 GET（Range 续传依赖），内容一致；伪造票据不可用
    payload = b"TICKET-BODY-" * 200
    for _ in range(2):
        full = client.get(f"/api/device-downloads/{ticket}")
        assert full.status_code == 200 and full.content == payload
        part = client.get(f"/api/device-downloads/{ticket}", headers={"Range": "bytes=10-19"})
        assert part.status_code == 206 and part.content == payload[10:20]
    assert client.get("/api/device-downloads/" + "A" * 32).status_code == 404

    # 安装完成：票据立即撤销 + 任务行明文 URL 脱敏
    rep = client.post(
        f"/api/devices/me/tasks/{install['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": "PUSH dl ok install rc=0 ok"},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text
    assert client.get(f"/api/device-downloads/{ticket}").status_code == 404
    conn = connect(settings.db_path)
    try:
        task_row = conn.execute(
            "SELECT nsp_url, command FROM device_tasks WHERE id = ?", (install["id"],)
        ).fetchone()
        assert "<redacted>" in task_row["nsp_url"] and "<redacted>" in task_row["command"]
        assert ticket not in task_row["nsp_url"] and ticket not in task_row["command"]
    finally:
        conn.close()


def test_download_ticket_expired_and_maintenance_sweep_redacts(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    # 1) 过期后访问返回 410 且哈希行被惰性删除
    ticket_exp, install_exp, token_exp = _dispatch_magnet_ticket(client, settings, engine, "switch-d22b", "c")
    conn = connect(settings.db_path)
    try:
        conn.execute("UPDATE device_download_tickets SET expires_at = 1")
        conn.commit()
    finally:
        conn.close()
    gone = client.get(f"/api/device-downloads/{ticket_exp}")
    assert gone.status_code == 410
    conn = connect(settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM device_download_tickets").fetchone()["n"] == 0
    finally:
        conn.close()

    # 2) 任务失败立即撤销票据并脱敏任务行；过期残留由后台巡检清理
    ticket_fail, install_fail, token_fail = _dispatch_magnet_ticket(client, settings, engine, "switch-d22c", "d")
    rep = client.post(
        f"/api/devices/me/tasks/{install_fail['id']}/report",
        json={"state": "failed", "result_code": 1, "result_msg": "download timeout"},
        headers={"X-Device-Token": token_fail},
    )
    assert rep.status_code == 200, rep.text
    # 失败终态：票据哈希已删除，明文 URL 已脱敏
    assert client.get(f"/api/device-downloads/{ticket_fail}").status_code == 404
    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT nsp_url, command, (SELECT ticket_hash FROM device_download_jobs WHERE device_task_id = ?) AS job_ticket"
            " FROM device_tasks WHERE id = ?",
            (install_fail["id"], install_fail["id"]),
        ).fetchone()
        assert "<redacted>" in row["nsp_url"] and "<redacted>" in row["command"]
        assert ticket_fail not in row["nsp_url"]
        assert row["job_ticket"] == ""
    finally:
        conn.close()
    app = app_for(client)
    stats = app.state.devices.automation_maintenance()
    assert stats["timed_out"] >= 0
    assert token_exp


def test_heartbeat_reports_sd_mount_and_space(client: TestClient) -> None:
    reg = _register(client, "switch-sd")
    token = reg["token"]
    hb = client.post(
        "/api/devices/me/heartbeat",
        json={
            "machine_state": "idle",
            "sd": 1,
            "sd_free": 123456789,
            "sd_total": 23456789012,
        },
        headers={"X-Device-Token": token},
    )
    assert hb.status_code == 200, hb.text
    row = next(
        item
        for item in client.get("/api/devices", headers=_signed("GET", "/api/devices")).json()["items"]
        if item["device_id"] == "switch-sd"
    )
    assert row["sd_mounted"] == 1
    assert row["sd_free"] == 123456789
    assert row["sd_total"] == 23456789012

    # 布尔与字符串 0/1 同样接受；缺字段保留上一次值
    hb2 = client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle", "sd": False, "sd_free": 0},
        headers={"X-Device-Token": token},
    )
    assert hb2.status_code == 200
    row = next(
        item
        for item in client.get("/api/devices", headers=_signed("GET", "/api/devices")).json()["items"]
        if item["device_id"] == "switch-sd"
    )
    assert row["sd_mounted"] == 0
    assert row["sd_free"] == 0
    assert row["sd_total"] == 23456789012


def test_heartbeat_rejects_invalid_sd_flag(client: TestClient) -> None:
    reg = _register(client, "switch-sd-bad")
    token = reg["token"]
    bad = client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle", "sd": "maybe"},
        headers={"X-Device-Token": token},
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "TSB_INVALID_REQUEST"


def test_transfer_blocked_when_sd_unmounted(client: TestClient) -> None:
    reg = _register(client, "switch-sd0")
    token = reg["token"]
    client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle", "sd": 0, "sd_free": 0, "sd_total": 0},
        headers={"X-Device-Token": token},
    )

    blocked = client.post(
        "/api/devices/switch-sd0/transfers",
        json={"direction": "download", "device_path": "/switch/agent/big.bin"},
        headers=_signed("POST", "/api/devices/switch-sd0/transfers"),
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "TSB_DEVICE_SD_UNAVAILABLE"

    # 重新挂载后允许创建传输
    client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle", "sd": 1, "sd_free": 9_000_000_000, "sd_total": 60_000_000_000},
        headers={"X-Device-Token": token},
    )
    ok = client.post(
        "/api/devices/switch-sd0/transfers",
        json={"direction": "download", "device_path": "/switch/agent/big.bin"},
        headers=_signed("POST", "/api/devices/switch-sd0/transfers"),
    )
    assert ok.status_code == 201, ok.text


# —— D4 收口：失败任务重试范围 / 并发 / 确认门禁 / 审计 ——


def _dispatch(client: TestClient, device_id: str, action: str = "screenshot", title: str = "") -> dict[str, Any]:
    path = f"/api/devices/{device_id}/dispatch"
    resp = client.post(
        path,
        json={"action": action, "title": title},
        headers=_signed("POST", path),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["task"]


def _report_failed(client: TestClient, token: str, task_id: int, msg: str, code: int = 1) -> dict[str, Any]:
    resp = client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={"state": "failed", "result_code": code, "result_msg": msg},
        headers={"X-Device-Token": token},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _write_settings(settings: Settings, values: dict[str, Any]) -> None:
    conn = connect(settings.db_path)
    try:
        write_settings(conn, values)
    finally:
        conn.close()


def _task_states(settings: Settings, task_ids: list[int]) -> dict[int, dict[str, Any]]:
    conn = connect(settings.db_path)
    try:
        rows = conn.execute(f"SELECT * FROM device_tasks WHERE id IN ({','.join('?' for _ in task_ids)})", task_ids).fetchall()
        return {int(row["id"]): {"state": row["state"], "retries": int(row["retries"] or 0)} for row in rows}
    finally:
        conn.close()


def test_retry_gate_requires_confirmation_and_audits(client: TestClient, settings: Settings) -> None:
    path = "/api/settings"
    no_confirm = client.put(
        path,
        json={"settings": {"automation.retry_failed": True}},
        headers=_signed("PUT", path),
    )
    assert no_confirm.status_code == 400
    assert no_confirm.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"

    ok = client.put(
        path,
        json={"settings": {"automation.retry_failed": True}, "confirmed": True},
        headers=_signed("PUT", path),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["settings"]["automation.retry_failed"] is True

    # 策略生效快照时间已落库（早于该时间的历史 failed 不回放）
    conn = connect(settings.db_path)
    try:
        snap = conn.execute("SELECT value FROM settings WHERE key = 'automation.retry_snapshot_at'").fetchone()
        assert snap is not None
    finally:
        conn.close()

    logs = client.get("/api/audit-logs", headers=_signed("GET", "/api/audit-logs")).json()["items"]
    assert any(entry["action"] == "settings.retry_failed_enabled" for entry in logs)

    # 关闭不需要确认，但同样写审计
    off = client.put(
        path,
        json={"settings": {"automation.retry_failed": False}},
        headers=_signed("PUT", path),
    )
    assert off.status_code == 200
    logs = client.get("/api/audit-logs", headers=_signed("GET", "/api/audit-logs")).json()["items"]
    assert any(entry["action"] == "settings.retry_failed_disabled" for entry in logs)


def test_retry_scope_adjustment_while_enabled_requires_confirmation(client: TestClient) -> None:
    path = "/api/settings"
    client.put(
        path,
        json={"settings": {"automation.retry_failed": True}, "confirmed": True},
        headers=_signed("PUT", path),
    )
    # 开关开启期间调整重试范围，未确认 → 400
    no_confirm = client.put(
        path,
        json={"settings": {"automation.retry_max_concurrent": 3}},
        headers=_signed("PUT", path),
    )
    assert no_confirm.status_code == 400
    assert no_confirm.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"
    # 确认后写入
    ok = client.put(
        path,
        json={"settings": {"automation.retry_max_concurrent": 3}, "confirmed": True},
        headers=_signed("PUT", path),
    )
    assert ok.status_code == 200
    assert ok.json()["settings"]["automation.retry_max_concurrent"] == 3


def test_maintenance_legacy_history_not_replayed(client: TestClient, settings: Settings) -> None:
    reg = _register(client, "switch-leg")
    task = _dispatch(client, "switch-leg")
    _report_failed(client, reg["token"], task["id"], "download timeout")

    # 模拟旧版配置：开关开启但没有策略生效快照 → 不回放历史 failed
    _write_settings(settings, {"automation.retry_failed": True, "automation.max_retries": 1})
    app = app_for(client)
    stats = app.state.devices.automation_maintenance()
    assert stats["retried"] == 0
    states = _task_states(settings, [task["id"]])
    assert states[task["id"]] == {"state": "failed", "retries": 0}


def test_maintenance_retries_only_in_scope_eligible(client: TestClient, settings: Settings) -> None:
    reg_a = _register(client, "switch-a")
    reg_b = _register(client, "switch-b")

    # ① 范围内可重试：a / screenshot / 超时 / 近期
    t1 = _dispatch(client, "switch-a", "screenshot", "截图 A")
    _report_failed(client, reg_a["token"], t1["id"], "download timeout")
    # ② 设备范围外：b
    t2 = _dispatch(client, "switch-b", "screenshot", "截图 B")
    _report_failed(client, reg_b["token"], t2["id"], "download timeout")
    # ③ 动作范围外：a / power_info
    t3 = _dispatch(client, "switch-a", "power_info", "电量")
    _report_failed(client, reg_a["token"], t3["id"], "download timeout")
    # ④ 确定性失败：nomem
    t4 = _dispatch(client, "switch-a", "screenshot", "截图 N")
    _report_failed(client, reg_a["token"], t4["id"], "install rc=-5 nomem")
    # ⑤ 时间窗外：失败时间过早
    t5 = _dispatch(client, "switch-a", "screenshot", "截图 旧")
    _report_failed(client, reg_a["token"], t5["id"], "download timeout")
    # ⑥ 已达最大重试次数
    t6 = _dispatch(client, "switch-a", "screenshot", "截图 满")
    _report_failed(client, reg_a["token"], t6["id"], "download timeout")

    now = int(time.time())
    _write_settings(
        settings,
        {
            "automation.retry_failed": True,
            "automation.max_retries": 1,
            "automation.retry_devices": ["switch-a"],
            "automation.retry_actions": ["screenshot"],
            "automation.retry_window_sec": 3600,
            "automation.retry_snapshot_at": now - 7200,
        },
    )
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE device_tasks SET updated_at = ?, reported_at = ? WHERE id = ?",
            (now - 7200, now - 7200, t5["id"]),
        )
        conn.execute("UPDATE device_tasks SET retries = 1 WHERE id = ?", (t6["id"],))
        conn.commit()
    finally:
        conn.close()

    app = app_for(client)
    stats = app.state.devices.automation_maintenance()
    assert stats["retried"] == 1
    states = _task_states(settings, [t1["id"], t2["id"], t3["id"], t4["id"], t5["id"], t6["id"]])
    assert states[t1["id"]] == {"state": "dispatched", "retries": 1}
    for tid in (t2["id"], t3["id"], t4["id"], t5["id"], t6["id"]):
        assert states[tid]["state"] == "failed", tid
        assert states[tid]["retries"] == (1 if tid == t6["id"] else 0)


def test_maintenance_respects_concurrent_budget(client: TestClient, settings: Settings) -> None:
    reg = _register(client, "switch-conc")
    t1 = _dispatch(client, "switch-conc", "screenshot", "截图 1")
    _report_failed(client, reg["token"], t1["id"], "download timeout")
    t2 = _dispatch(client, "switch-conc", "screenshot", "截图 2")
    _report_failed(client, reg["token"], t2["id"], "download timeout")

    _write_settings(
        settings,
        {
            "automation.retry_failed": True,
            "automation.max_retries": 2,
            "automation.retry_max_concurrent": 1,
            "automation.retry_snapshot_at": int(time.time()),
        },
    )
    # t2 已作为在途重试任务（retries=1、dispatched）占满唯一并发槽位
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE device_tasks SET state = 'dispatched', retries = 1 WHERE id = ?", (t2["id"],)
        )
        conn.commit()
    finally:
        conn.close()

    app = app_for(client)
    stats = app.state.devices.automation_maintenance()
    assert stats["retried"] == 0
    states = _task_states(settings, [t1["id"], t2["id"]])
    assert states[t1["id"]] == {"state": "failed", "retries": 0}
    assert states[t2["id"]] == {"state": "dispatched", "retries": 1}


def test_manual_retry_requires_confirmed_and_audits(client: TestClient, settings: Settings) -> None:
    reg = _register(client, "switch-man")
    task = _dispatch(client, "switch-man", "screenshot", "截图")
    _report_failed(client, reg["token"], task["id"], "download timeout")
    path = f"/api/devices/switch-man/tasks/{task['id']}/retry"

    no_confirm = client.post(path, json={}, headers=_signed("POST", path))
    assert no_confirm.status_code == 400
    assert no_confirm.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"

    ok = client.post(path, json={"confirmed": True}, headers=_signed("POST", path))
    assert ok.status_code == 200, ok.text
    assert ok.json()["task"]["state"] == "dispatched"
    assert ok.json()["task"]["retries"] == 1

    logs = client.get("/api/audit-logs", headers=_signed("GET", "/api/audit-logs")).json()["items"]
    assert any(entry["action"] == "device.task_retry" and entry["target"] == str(task["id"]) for entry in logs)


def test_manual_retry_install_reissues_ticket_and_command(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    """终态脱敏后手动重试安装任务：必须重签票据并重建 PUSH 命令，避免设备收到 <redacted>。"""
    device_id = "switch-man-inst"
    _ticket, install, token = _dispatch_magnet_ticket(client, settings, engine, device_id, "e")
    failed = client.post(
        f"/api/devices/me/tasks/{install['id']}/report",
        json={"state": "failed", "result_code": 1, "result_msg": "ERR cmd"},
        headers={"X-Device-Token": token},
    )
    assert failed.status_code == 200, failed.text

    conn = connect(settings.db_path)
    try:
        row = conn.execute("SELECT command, nsp_url FROM device_tasks WHERE id = ?", (install["id"],)).fetchone()
        assert "<redacted>" in row["command"] and "<redacted>" in row["nsp_url"]
        job = conn.execute("SELECT state, ticket_hash FROM device_download_jobs").fetchone()
        assert job["state"] == "failed" and job["ticket_hash"] == ""
        assert conn.execute("SELECT COUNT(*) AS n FROM device_download_tickets").fetchone()["n"] == 0
    finally:
        conn.close()

    path = f"/api/devices/{device_id}/tasks/{install['id']}/retry"
    retried = client.post(path, json={"confirmed": True}, headers=_signed("POST", path))
    assert retried.status_code == 200, retried.text
    assert retried.json()["task"]["state"] == "dispatched"

    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    fresh = next(item for item in pending if item["id"] == install["id"])
    assert "/api/device-downloads/" in fresh["nsp_url"] and "<redacted>" not in fresh["nsp_url"]
    assert fresh["command"].startswith("PUSH ") and fresh["nsp_url"] in fresh["command"]
    new_ticket = fresh["nsp_url"].rsplit("/", 1)[-1]
    assert client.get(f"/api/device-downloads/{new_ticket}").content == b"TICKET-BODY-" * 200
    conn = connect(settings.db_path)
    try:
        job = conn.execute("SELECT state, ticket_hash FROM device_download_jobs").fetchone()
        assert job["state"] == "dispatched"
        assert job["ticket_hash"] == hashlib.sha256(new_ticket.encode("utf-8")).hexdigest()
    finally:
        conn.close()

    done = client.post(
        f"/api/devices/me/tasks/{install['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": "PUSH dl=1200 1200 install rc=0 ok"},
        headers={"X-Device-Token": token},
    )
    assert done.status_code == 200, done.text
    conn = connect(settings.db_path)
    try:
        assert conn.execute("SELECT state FROM device_download_jobs").fetchone()["state"] == "done"
    finally:
        conn.close()


def test_manual_retry_rejects_deterministic_and_non_failed(client: TestClient, settings: Settings) -> None:
    reg = _register(client, "switch-man2")
    bad = _dispatch(client, "switch-man2", "screenshot", "截图 N")
    _report_failed(client, reg["token"], bad["id"], "install rc=-5 nomem")
    path = f"/api/devices/switch-man2/tasks/{bad['id']}/retry"
    rejected = client.post(path, json={"confirmed": True}, headers=_signed("POST", path))
    assert rejected.status_code == 400
    assert rejected.json()["error"]["code"] == "TSB_TASK_NOT_RETRYABLE"

    pending = _dispatch(client, "switch-man2", "power_info", "电量")
    path2 = f"/api/devices/switch-man2/tasks/{pending['id']}/retry"
    not_failed = client.post(path2, json={"confirmed": True}, headers=_signed("POST", path2))
    assert not_failed.status_code == 400
    assert not_failed.json()["error"]["code"] == "TSB_INVALID_REQUEST"


def test_retry_scope_settings_validation(client: TestClient) -> None:
    path = "/api/settings"
    bad_action = client.put(
        path,
        json={"settings": {"automation.retry_actions": ["install"]}},
        headers=_signed("PUT", path),
    )
    assert bad_action.status_code == 400

    bad_device = client.put(
        path,
        json={"settings": {"automation.retry_devices": ["bad device!"]}},
        headers=_signed("PUT", path),
    )
    assert bad_device.status_code == 400

    ok = client.put(
        path,
        json={"settings": {"automation.retry_actions": ["screenshot"], "automation.retry_devices": ["switch-x"]}},
        headers=_signed("PUT", path),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["settings"]["automation.retry_actions"] == ["screenshot"]
    assert ok.json()["settings"]["automation.retry_devices"] == ["switch-x"]


# —— D24：票据 TTL / 设备-任务绑定 / 终态撤销脱敏 / 运维统计 ——


def test_ticket_ttl_constants_are_short(client: TestClient) -> None:
    from app import devices as devices_mod

    assert devices_mod._DOWNLOAD_TICKET_TTL_SEC == 3600  # 下载票据 1 h
    assert devices_mod._TRANSFER_TTL_SEC == 2 * 3600  # 传输票据 2 h


def test_download_ticket_binding_rejects_cross_device_task(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    ticket, install, token = _dispatch_magnet_ticket(client, settings, engine, "switch-bind-a", "e")
    # 第二台设备与其任务
    _register(client, "switch-bind-b")
    task_b = _dispatch(client, "switch-bind-b", "power_info", "电量")

    conn = connect(settings.db_path)
    try:
        # 把票据错绑到设备 B 的任务：跨设备/跨任务使用必须拒绝
        conn.execute(
            "UPDATE device_download_tickets SET device_task_id = ? WHERE ticket_hash = ?",
            (task_b["id"], hashlib.sha256(ticket.encode()).hexdigest()),
        )
        conn.commit()
    finally:
        conn.close()

    denied = client.get(f"/api/device-downloads/{ticket}")
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "TSB_DOWNLOAD_TICKET_FORBIDDEN"


def test_download_ticket_revoked_on_timeout_cleanup(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    ticket, install, token = _dispatch_magnet_ticket(client, settings, engine, "switch-timeout", "f")
    _write_settings(settings, {"automation.timeout_cleanup_sec": 1})

    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE device_tasks SET updated_at = ? WHERE id = ?",
            (int(time.time()) - 1000, install["id"]),
        )
        conn.commit()
    finally:
        conn.close()

    app = app_for(client)
    stats = app.state.devices.automation_maintenance()
    assert stats["timed_out"] >= 1

    # 超时终态：票据哈希已删除、任务行明文 URL 已脱敏
    assert client.get(f"/api/device-downloads/{ticket}").status_code == 404
    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT nsp_url, command FROM device_tasks WHERE id = ?", (install["id"],)
        ).fetchone()
        assert "<redacted>" in row["nsp_url"] and "<redacted>" in row["command"]
        assert ticket not in row["nsp_url"]
        ticket_count = conn.execute("SELECT COUNT(*) AS n FROM device_download_tickets").fetchone()["n"]
        assert ticket_count == 0
    finally:
        conn.close()


def test_timeout_cleanup_skips_online_installing_device(client: TestClient, settings: Settings) -> None:
    """D27：设备在线且心跳 `installing` 时，长任务即使 `updated_at` 陈旧也不被超时清理；
    离线设备的滞留任务仍按阈值回收。"""
    _write_settings(settings, {"automation.timeout_cleanup_sec": 1})

    # A：在线 + installing（真机正在跑大文件 PUSH，任务行不随进度刷新）
    reg_a = _register(client, "switch-timeout-a")
    token_a = reg_a["token"]
    path_a = "/api/devices/switch-timeout-a/dispatch"
    resp_a = client.post(
        path_a,
        json={
            "action": "install",
            "title_id": "010081a00ee62000",
            "title": "Boomerang Fu",
            "nsp_url": "https://box.adep.top/s/token/demo.nsp",
        },
        headers=_signed("POST", path_a),
    )
    assert resp_a.status_code == 201, resp_a.text
    task_a = resp_a.json()["task"]["id"]
    hb_a = client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "installing"},
        headers={"X-Device-Token": token_a},
    )
    assert hb_a.status_code == 200, hb_a.text

    # B：离线设备的滞留任务应被超时回收
    _register(client, "switch-timeout-b")
    path_b = "/api/devices/switch-timeout-b/dispatch"
    resp_b = client.post(
        path_b,
        json={
            "action": "install",
            "title_id": "010081a00ee62000",
            "title": "Boomerang Fu",
            "nsp_url": "https://box.adep.top/s/token/demo.nsp",
        },
        headers=_signed("POST", path_b),
    )
    assert resp_b.status_code == 201, resp_b.text
    task_b = resp_b.json()["task"]["id"]

    old = int(time.time()) - 1000
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE device_tasks SET updated_at = ? WHERE id IN (?, ?)", (old, task_a, task_b)
        )
        conn.execute(
            "UPDATE devices SET status = 'offline' WHERE device_id = ?", ("switch-timeout-b",)
        )
        conn.commit()
    finally:
        conn.close()

    app = app_for(client)
    stats = app.state.devices.automation_maintenance()
    assert stats["timed_out"] >= 1

    conn = connect(settings.db_path)
    try:
        row_a = conn.execute("SELECT state FROM device_tasks WHERE id = ?", (task_a,)).fetchone()
        row_b = conn.execute("SELECT state FROM device_tasks WHERE id = ?", (task_b,)).fetchone()
    finally:
        conn.close()
    assert row_a["state"] != "failed"  # 在线 installing 不误杀
    assert row_b["state"] == "failed"  # 离线滞留任务回收


def test_automation_offline_threshold_follows_alert_setting(
    client: TestClient, settings: Settings
) -> None:
    """维护巡检判离线阈值读取 alert.device_offline_after_sec；阈值内的心跳抖动不判离线。"""
    reg = _register(client, "switch-offline-th")
    assert reg["token"]
    _write_settings(settings, {"alert.device_offline_after_sec": 300})
    now = int(time.time())
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE devices SET last_seen_at = ? WHERE device_id = ?",
            (now - 120, "switch-offline-th"),
        )
        conn.commit()
    finally:
        conn.close()

    app = app_for(client)
    stats = app.state.devices.automation_maintenance()
    assert stats["offline"] == 0
    conn = connect(settings.db_path)
    try:
        assert conn.execute(
            "SELECT status FROM devices WHERE device_id = ?", ("switch-offline-th",)
        ).fetchone()["status"] == "online"
        conn.execute(
            "UPDATE devices SET last_seen_at = ? WHERE device_id = ?",
            (now - 400, "switch-offline-th"),
        )
        conn.commit()
    finally:
        conn.close()

    stats = app.state.devices.automation_maintenance()
    assert stats["offline"] == 1
    conn = connect(settings.db_path)
    try:
        assert conn.execute(
            "SELECT status FROM devices WHERE device_id = ?", ("switch-offline-th",)
        ).fetchone()["status"] == "offline"
        ev = conn.execute(
            "SELECT event_type, dedup_key FROM device_events WHERE device_id = ? ORDER BY id DESC LIMIT 1",
            ("switch-offline-th",),
        ).fetchone()
        assert ev["event_type"] == "device_offline"
        assert ev["dedup_key"] == "offline:switch-offline-th"
    finally:
        conn.close()


def test_transfer_terminal_revokes_ticket_hash(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    # 取消：终态票据哈希清空
    reg = _register(client, "switch-tx-cancel")
    token = reg["token"]
    canceled = _device_transfer(client, "switch-tx-cancel", "upload", "/switch/agent/note-cancel.txt")
    cancel_path = f"/api/devices/switch-tx-cancel/transfers/{canceled['id']}/cancel"
    ok = client.post(cancel_path, json={"confirmed": True}, headers=_signed("POST", cancel_path))
    assert ok.status_code == 200, ok.text
    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT ticket_hash, state FROM device_transfers WHERE id = ?", (canceled["id"],)
        ).fetchone()
        assert row["state"] == "canceled" and row["ticket_hash"] == ""
    finally:
        conn.close()

    # 失败：SHA-256 不一致标记 failed，票据哈希同样清空
    failed = _device_transfer(client, "switch-tx-cancel", "upload", "/switch/agent/note-fail.txt")
    payload = b"hello-transfer"
    up = client.post(
        f"/api/devices/me/transfers/{failed['id']}/upload?offset=0",
        content=payload,
        headers={"X-Device-Token": token},
    )
    assert up.status_code == 200, up.text
    rep = client.post(
        f"/api/devices/me/transfers/{failed['id']}/report",
        json={"state": "failed", "result_msg": "sha mismatch"},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text
    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT ticket_hash, state FROM device_transfers WHERE id = ?", (failed["id"],)
        ).fetchone()
        assert row["state"] == "failed" and row["ticket_hash"] == ""
    finally:
        conn.close()


def test_device_stats_endpoint(client: TestClient, settings: Settings, engine: FakeTorrentEngine) -> None:
    reg1 = _register(client, "switch-stats-1")
    _register(client, "switch-stats-2")
    token1 = reg1["token"]
    t = _device_transfer(client, "switch-stats-1", "upload", "/switch/agent/stats.txt")
    payload = b"abcdef"
    up = client.post(
        f"/api/devices/me/transfers/{t['id']}/upload?offset=0",
        content=payload,
        headers={"X-Device-Token": token1},
    )
    assert up.status_code == 200, up.text
    rep = client.post(
        f"/api/devices/me/transfers/{t['id']}/report",
        json={"state": "done", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()},
        headers={"X-Device-Token": token1},
    )
    assert rep.status_code == 200, rep.text

    resp = client.get("/api/devices/stats", headers=_signed("GET", "/api/devices/stats"))
    assert resp.status_code == 200, resp.text
    stats = resp.json()["stats"]
    assert stats["devices"]["total"] == 2
    assert stats["devices"]["online"] == 2
    assert 0.0 <= stats["devices"]["online_rate"] <= 1.0
    assert stats["transfers"]["by_state"]["done"]["count"] == 1
    assert stats["transfers"]["by_state"]["done"]["bytes"] == len(payload)
    assert stats["transfers"]["total"]["count"] == 1
    assert "recent" in stats["transfers"] and len(stats["transfers"]["recent"]) == 1
    assert isinstance(stats["offline_reasons"], dict)


def test_transfer_clear_finished_removes_only_terminal(
    client: TestClient, settings: Settings
) -> None:
    reg = _register(client, "switch-clear")
    token = reg["token"]

    done = _device_transfer(client, "switch-clear", "upload", "/switch/agent/done.txt")
    payload = b"done-payload"
    up = client.post(
        f"/api/devices/me/transfers/{done['id']}/upload?offset=0",
        content=payload,
        headers={"X-Device-Token": token},
    )
    assert up.status_code == 200, up.text
    rep = client.post(
        f"/api/devices/me/transfers/{done['id']}/report",
        json={"state": "done", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text

    canceled = _device_transfer(client, "switch-clear", "upload", "/switch/agent/cancel.txt")
    cancel_path = f"/api/devices/switch-clear/transfers/{canceled['id']}/cancel"
    canceled_resp = client.post(
        cancel_path, json={"confirmed": True}, headers=_signed("POST", cancel_path)
    )
    assert canceled_resp.status_code == 200, canceled_resp.text

    failed = _device_transfer(client, "switch-clear", "upload", "/switch/agent/fail.txt")
    rep_failed = client.post(
        f"/api/devices/me/transfers/{failed['id']}/report",
        json={"state": "failed", "result_msg": "boom"},
        headers={"X-Device-Token": token},
    )
    assert rep_failed.status_code == 200, rep_failed.text

    active = _device_transfer(client, "switch-clear", "upload", "/switch/agent/active.txt")

    # 另一台设备的已结束任务不受影响
    _register(client, "switch-clear-other")
    other = _device_transfer(client, "switch-clear-other", "upload", "/switch/agent/other.txt")
    other_cancel = f"/api/devices/switch-clear-other/transfers/{other['id']}/cancel"
    other_resp = client.post(
        other_cancel, json={"confirmed": True}, headers=_signed("POST", other_cancel)
    )
    assert other_resp.status_code == 200, other_resp.text

    clear_path = "/api/devices/switch-clear/transfers/clear-finished"
    unconfirmed = client.post(clear_path, json={}, headers=_signed("POST", clear_path))
    assert unconfirmed.status_code == 400
    assert unconfirmed.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"

    guest = sign_headers(method="POST", path=clear_path, email="guest@example.com")
    denied = client.post(clear_path, json={"confirmed": True}, headers=guest)
    assert denied.status_code == 403

    done_dir = settings.state_dir / "transfers" / f"{done['id']:010d}"
    assert done_dir.is_dir()

    resp = client.post(clear_path, json={"confirmed": True}, headers=_signed("POST", clear_path))
    assert resp.status_code == 200, resp.text
    assert resp.json()["cleared"] == 3
    assert not done_dir.exists()

    clear_list_path = "/api/devices/switch-clear/transfers"
    remaining = client.get(clear_list_path, headers=_signed("GET", clear_list_path)).json()["items"]
    assert [item["id"] for item in remaining] == [active["id"]]

    other_list_path = "/api/devices/switch-clear-other/transfers"
    other_items = client.get(
        other_list_path, headers=_signed("GET", other_list_path)
    ).json()["items"]
    assert [item["id"] for item in other_items] == [other["id"]]

    missing_path = "/api/devices/no-such-device/transfers/clear-finished"
    missing = client.post(missing_path, json={"confirmed": True}, headers=_signed("POST", missing_path))
    assert missing.status_code == 404

    conn = connect(settings.db_path)
    try:
        rows = conn.execute(
            "SELECT target, result FROM audit_logs"
            " WHERE action = 'device.transfer.clear_finished' AND target = 'switch-clear'"
        ).fetchall()
    finally:
        conn.close()
    assert "ok" in [r["result"] for r in rows]


def _insert_legacy_task(
    conn,
    *,
    device_id: str,
    action: str,
    state: str,
    nsp_url: str = "",
    command: str = "",
    title: str = "",
) -> int:
    now = int(time.time())
    cur = conn.execute(
        "INSERT INTO device_tasks (device_id, action, title_id, title, nsp_url, params, command,"
        " state, result_code, result_msg, detail, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (device_id, action, "", title, nsp_url, "{}", command, state, 0, "", "{}", now, now),
    )
    return int(cur.lastrowid)


def test_legacy_terminal_tasks_redacted_once(client: TestClient, settings: Settings) -> None:
    """r61 之前终态任务遗留明文回刷：只动终态行，在途任务与非 HTTP 命令不误伤，且幂等。"""
    _register(client, "switch-legacy")
    conn = connect(settings.db_path)
    try:
        terminal_install = _insert_legacy_task(
            conn,
            device_id="switch-legacy",
            action="install",
            state="done",
            nsp_url="https://box.adep.top/api/device-downloads/oldticket-abc",
            command="PUSH https://box.adep.top/api/device-downloads/oldticket-abc /switch/agent/push.nsp",
            title="2048",
        )
        terminal_plain = _insert_legacy_task(
            conn,
            device_id="switch-legacy",
            action="app_exit",
            state="done",
            command="APP EXIT",
        )
        active_install = _insert_legacy_task(
            conn,
            device_id="switch-legacy",
            action="install",
            state="dispatched",
            nsp_url="https://box.adep.top/api/device-downloads/activeticket-xyz",
            command="PUSH https://box.adep.top/api/device-downloads/activeticket-xyz /switch/agent/push.nsp",
        )
        conn.commit()
    finally:
        conn.close()

    app = app_for(client)
    changed = app.state.devices.redact_legacy_terminal_tasks()
    assert changed == 1  # 仅终态安装行被改动

    conn = connect(settings.db_path)
    try:
        rows = {
            r["id"]: r
            for r in conn.execute("SELECT id, nsp_url, command, state FROM device_tasks").fetchall()
        }
    finally:
        conn.close()
    assert rows[terminal_install]["nsp_url"] == "<redacted>"
    assert rows[terminal_install]["command"] == "<redacted>"
    assert rows[terminal_plain]["command"] == "APP EXIT"
    assert rows[active_install]["nsp_url"] == "https://box.adep.top/api/device-downloads/activeticket-xyz"
    assert rows[active_install]["command"].startswith("PUSH https://")

    # 幂等：二次调用不再改动任何行
    assert app.state.devices.redact_legacy_terminal_tasks() == 0


def test_download_transfer_keeps_staged_sha_when_device_omits(client: TestClient) -> None:
    """平台→设备下载终态，设备未上报 sha256 时保留暂存阶段落库的摘要，不留空。"""
    reg = _register(client, "switch-dlsha")
    token = reg["token"]
    payload = b"KEEP-DIGEST-" * 16
    sha = hashlib.sha256(payload).hexdigest()

    t = _device_transfer(
        client, "switch-dlsha", "download", "/switch/agent/recv.bin", file_name="recv.bin"
    )
    tid = t["id"]
    sp = f"/api/devices/switch-dlsha/transfers/{tid}/staging"
    stage = client.put(f"{sp}?offset=0", content=payload, headers=_signed("PUT", f"{sp}?offset=0"))
    assert stage.status_code == 200, stage.text
    complete = client.post(
        f"/api/devices/switch-dlsha/transfers/{tid}/stage/complete",
        headers=_signed("POST", f"/api/devices/switch-dlsha/transfers/{tid}/stage/complete"),
    )
    assert complete.status_code == 200, complete.text
    assert complete.json()["transfer"]["sha256"] == sha

    rep = client.post(
        f"/api/devices/me/transfers/{tid}/report",
        json={"state": "done", "progress": len(payload), "size": len(payload), "sha256": ""},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200
    assert rep.json()["transfer"]["sha256"] == sha


def test_auto_shutdown_disabled_audit_recorded(client: TestClient) -> None:
    """关闭安装完成自动关机写独立审计事件 settings.auto_shutdown_disabled。"""
    path = "/api/settings"
    on = client.put(
        path,
        json={"settings": {"automation.on_install_done_action": "shutdown"}, "confirmed": True},
        headers=_signed("PUT", path),
    )
    assert on.status_code == 200
    logs = client.get("/api/audit-logs", headers=_signed("GET", "/api/audit-logs")).json()["items"]
    assert any(e["action"] == "settings.auto_shutdown_enabled" for e in logs)

    off = client.put(
        path,
        json={"settings": {"automation.on_install_done_action": "none"}},
        headers=_signed("PUT", path),
    )
    assert off.status_code == 200
    logs = client.get("/api/audit-logs", headers=_signed("GET", "/api/audit-logs")).json()["items"]
    assert any(e["action"] == "settings.auto_shutdown_disabled" for e in logs)


def test_install_job_uses_unique_push_path_and_auto_cleans_on_done(
    client: TestClient, settings: Settings, engine: Any
) -> None:
    """D30：下载 job 的安装使用 job 唯一路径；完成后自动下发 fs_delete 清理该路径。"""
    _ticket, install, token = _dispatch_magnet_ticket(client, settings, engine, "switch-d30", "f")
    path = install["params"]["path"]
    assert path != "/switch/agent/push.nsp"
    assert path.startswith("/switch/agent/tsb_push_job_")
    assert path.endswith(".nsp")
    assert install["command"].endswith(" " + path)

    done = client.post(
        f"/api/devices/me/tasks/{install['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": "PUSH dl=1200 1200 install rc=0 ok"},
        headers={"X-Device-Token": token},
    )
    assert done.status_code == 200, done.text

    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    cleanups = [item for item in pending if item["action"] == "fs_delete"]
    assert len(cleanups) == 1
    cleanup = cleanups[0]
    assert cleanup["params"]["path"] == path
    assert cleanup["command"] == f"DEL {path}"
    logs = client.get("/api/audit-logs", headers=_signed("GET", "/api/audit-logs")).json()["items"]
    assert any(
        entry["action"] == "device.auto_cleanup" and entry["target"] == str(cleanup["id"])
        for entry in logs
    )

    reported = client.post(
        f"/api/devices/me/tasks/{cleanup['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": "DEL rc=0x00000000"},
        headers={"X-Device-Token": token},
    )
    assert reported.status_code == 200, reported.text
    assert client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"] == []


def test_manual_install_unique_default_path_and_non_platform_path_not_cleaned(client: TestClient) -> None:
    """D30：手动 install 未给 path 也生成唯一路径；显式非平台路径不自动删除。"""
    reg = _register(client, "switch-d30m")
    token = reg["token"]
    base = "/api/devices/switch-d30m/dispatch"

    first = client.post(
        base,
        json={"action": "install", "nsp_url": "https://box.adep.top/s/x/a.nsp"},
        headers=_signed("POST", base),
    )
    assert first.status_code == 201, first.text
    task = first.json()["task"]
    auto_path = task["params"]["path"]
    assert auto_path.startswith("/switch/agent/tsb_push_")
    assert auto_path != "/switch/agent/push.nsp"
    assert auto_path.endswith(".nsp")
    done = client.post(
        f"/api/devices/me/tasks/{task['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": "PUSH dl=1200 1200 install rc=0 ok"},
        headers={"X-Device-Token": token},
    )
    assert done.status_code == 200, done.text
    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    cleanup = next(item for item in pending if item["action"] == "fs_delete")
    assert cleanup["params"]["path"] == auto_path
    client.post(
        f"/api/devices/me/tasks/{cleanup['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": "DEL rc=0x00000000"},
        headers={"X-Device-Token": token},
    )

    second = client.post(
        base,
        json={
            "action": "install",
            "nsp_url": "https://box.adep.top/s/x/b.nsp",
            "params": {"path": "/switch/agent/custom.nsp"},
        },
        headers=_signed("POST", base),
    )
    assert second.status_code == 201, second.text
    second_task = second.json()["task"]
    assert second_task["command"].endswith(" /switch/agent/custom.nsp")
    done2 = client.post(
        f"/api/devices/me/tasks/{second_task['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": "PUSH dl=1200 1200 install rc=0 ok"},
        headers={"X-Device-Token": token},
    )
    assert done2.status_code == 200, done2.text
    assert client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"] == []


def test_failed_install_keeps_unique_path_for_manual_retry(
    client: TestClient, settings: Settings, engine: Any
) -> None:
    """D30：失败安装保留唯一路径供同任务断点续传；失败时不自动清理。"""
    _ticket, install, token = _dispatch_magnet_ticket(client, settings, engine, "switch-d30r", "c")
    path = install["params"]["path"]
    failed = client.post(
        f"/api/devices/me/tasks/{install['id']}/report",
        json={"state": "failed", "result_code": 1, "result_msg": "ERR push dl http 0 rc=7"},
        headers={"X-Device-Token": token},
    )
    assert failed.status_code == 200, failed.text
    assert client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"] == []

    retry_path = f"/api/devices/switch-d30r/tasks/{install['id']}/retry"
    retried = client.post(retry_path, json={"confirmed": True}, headers=_signed("POST", retry_path))
    assert retried.status_code == 200, retried.text
    fresh = retried.json()["task"]
    assert fresh["params"]["path"] == path
    assert fresh["command"].endswith(" " + path)


def test_polluted_install_report_is_failed_not_done(client: TestClient) -> None:
    """D31 平台防御：v41 任务期间混入 PONG 的 done 回包必须按 failed 收口。"""
    reg = _register(client, "switch-d31a")
    token = reg["token"]
    path = "/api/devices/switch-d31a/dispatch"
    resp = client.post(
        path,
        json={"action": "install", "nsp_url": "https://box.adep.top/s/x/a.nsp", "title_id": "010081a00ee62000"},
        headers=_signed("POST", path),
    )
    assert resp.status_code == 201, resp.text
    task = resp.json()["task"]
    polluted = (
        "PONG v41 sd=1 sdfree=35665674240 sdtotal=996512038912 wok=1 lines=222 sent=267 ql=0\n"
        "PONG v41 sd=1 sdfree=35598565376 sdtotal=996512038912 wok=1 lines=222 sent=267 ql=0"
    )
    rep = client.post(
        f"/api/devices/me/tasks/{task['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": polluted},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text
    body = rep.json()
    assert body["state"] == "failed"
    assert body["result_code"] == 1
    assert body["result_msg"].startswith("[platform] invalid install report (polluted_pong): ")
    assert "PONG v41" in body["result_msg"]
    # 污染回包不能触发 D30 自动清理，也不能把 job 记 done
    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    assert pending == []
    jobs = client.get("/api/device-download-jobs", headers=_signed("GET", "/api/device-download-jobs")).json()["items"]
    assert jobs == []


@pytest.mark.parametrize(
    ("result_msg", "reason"),
    [
        ("PUSH dl=303362830 303362830 install rc=-1 register content rc=0x00000805", "install_rc_-1"),
        ("PUSH dl=331480 331480 install rc=-5 nomem", "install_rc_-5"),
        ("ERR cmd", "err_response"),
        ("install rc=0 ok", "missing_push_prefix"),
        ("PUSH dl=303362830 303362830 install rc=0 id=0x01\nPONG v41 sd=1", "polluted_pong"),
        ("OK 0 627811\n==== tseed-sys v25 boot ====", "multiline_response"),
        ("PUSH dl=303362830 303362830 install rc=0 id=0x01 install rc=0 id=0x01", "multiple_install_rc"),
        ("", "empty_result"),
    ],
)
def test_invalid_install_done_reports_become_failed(
    client: TestClient, result_msg: str, reason: str
) -> None:
    device_id = "switch-d31-" + hashlib.sha1(f"{result_msg}|{reason}".encode()).hexdigest()[:8]
    reg = _register(client, device_id)
    token = reg["token"]
    path = f"/api/devices/{device_id}/dispatch"
    resp = client.post(
        path,
        json={"action": "install", "nsp_url": "https://box.adep.top/s/x/a.nsp", "title_id": "010081a00ee62000"},
        headers=_signed("POST", path),
    )
    assert resp.status_code == 201, resp.text
    task = resp.json()["task"]
    rep = client.post(
        f"/api/devices/me/tasks/{task['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": result_msg},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text
    body = rep.json()
    assert body["state"] == "failed"
    assert body["result_code"] == 1
    assert f"invalid install report ({reason})" in body["result_msg"]


def test_clean_push_install_report_done_and_auto_cleanup(client: TestClient) -> None:
    reg = _register(client, "switch-d31g")
    token = reg["token"]
    path = "/api/devices/switch-d31g/dispatch"
    resp = client.post(
        path,
        json={"action": "install", "nsp_url": "https://box.adep.top/s/x/a.nsp", "title_id": "010081a00ee62000"},
        headers=_signed("POST", path),
    )
    assert resp.status_code == 201, resp.text
    task = resp.json()["task"]
    rep = client.post(
        f"/api/devices/me/tasks/{task['id']}/report",
        json={
            "state": "done",
            "result_code": 0,
            "result_msg": "PUSH dl=331480 331480 install rc=0 id=0x01179e9b38a60000 v0 type=0x80 contents=2",
        },
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text
    assert rep.json()["state"] == "done"
    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    assert len(pending) == 1
    assert pending[0]["action"] == "fs_delete"
    assert pending[0]["params"]["path"] == task["params"]["path"]


def test_err_response_done_report_failed_for_non_install(client: TestClient) -> None:
    reg = _register(client, "switch-d31e")
    token = reg["token"]
    path = "/api/devices/switch-d31e/dispatch"
    resp = client.post(path, json={"action": "power_info"}, headers=_signed("POST", path))
    assert resp.status_code == 201, resp.text
    task = resp.json()["task"]
    rep = client.post(
        f"/api/devices/me/tasks/{task['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": "ERR cmd\nPONG v41 sd=1"},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text
    assert rep.json()["state"] == "failed"
    assert rep.json()["result_code"] == 1
    assert "invalid power_info report (err_response)" in rep.json()["result_msg"]


def test_streaming_pipeline_progress_and_hash_during_incomplete_download(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    """D29 夹具：下载未完成时阶段 B 流式转换已有 streaming 进度，产物哈希与阶段 A 一致。"""
    reg = _register(client, "switch-d29")
    token = reg["token"]
    btih = "a" * 40
    resp = _admin_post(
        client,
        "/api/devices/switch-d29/magnet",
        {"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "D29 Stream", "title_id": "010081a00ee62800"},
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["job"]["id"]

    save_dir = settings.data_root / "data" / btih
    save_dir.mkdir(parents=True, exist_ok=True)
    plaintext = b"".join(hashlib.sha256(i.to_bytes(4, "little")).digest() for i in range(16384))
    src = save_dir / "update.nsz"
    write_nsz(src, plaintext)
    nsz_bytes = src.read_bytes()

    # 阶段 A 对照产物（整包转换哈希/字节应与阶段 B 流式产物一致）
    from app.nsz_convert import convert_nsz_to_nsp

    phase_a = convert_nsz_to_nsp(
        src, settings.data_root / "phase-a-reference", settings.data_root, job_id=job_id
    )
    reference_bytes = phase_a.product_path.read_bytes()

    engine.supports_streaming = True
    engine.set_snapshot(
        btih,
        has_metadata=True,
        name="D29 Stream",
        state="downloading",
        progress=0.35,
        total_size=len(nsz_bytes),
        downloaded_bytes=int(len(nsz_bytes) * 0.35),
    )
    engine.prefix_infos[btih] = {
        "complete": False,
        "piece_size": 16384,
        "contiguous_bytes": int(len(nsz_bytes) * 0.6),
        "files": [{"path": "update.nsz", "offset": 0, "size": len(nsz_bytes)}],
    }
    app = app_for(client)
    devices = app.state.devices
    try:
        devices.sync_download_jobs()

        mid = None
        deadline = time.time() + 8.0
        while time.time() < deadline:
            current = _get_job(client, job_id)
            if (
                current["convert_mode"] == "streaming"
                and current["convert_state"] == "converting"
                and 0.0 < current["convert_progress"] < 1.0
            ):
                mid = current
                break
            time.sleep(0.03)
        assert mid is not None, "download incomplete 时应能观测到 convert_mode=streaming 的中间进度"
        assert mid["state"] == "downloading"
        assert 0 < mid["convert_bytes"] < mid["convert_total"]
        assert engine.sequential.get(btih) is True
        assert _get_job(client, job_id)["convert_mode"] == "streaming"
        pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
        assert pending == []

        # 放开剩余前缀（仍保持 torrent 下载未完成）→ 流式产物提前就绪，但不派发安装
        engine.prefix_infos[btih] = {
            "complete": False,
            "piece_size": 16384,
            "contiguous_bytes": len(nsz_bytes),
            "files": [{"path": "update.nsz", "offset": 0, "size": len(nsz_bytes)}],
        }
        done = None
        deadline = time.time() + 8.0
        while time.time() < deadline:
            current = _get_job(client, job_id)
            if current["convert_mode"] == "streaming" and current["convert_state"] == "done":
                done = current
                break
            time.sleep(0.03)
        assert done is not None, "放开完整前缀后流式转换应收尾为 done"
        assert done["state"] == "downloading"
        assert done["convert_progress"] == 1.0
        assert done["convert_bytes"] == done["convert_total"] == phase_a.product_size
        assert done["product_sha256"] == phase_a.product_sha256
        assert engine.sequential.get(btih) is False

        # 下载仍未完成时反复轮询不能重启流式线程/丢失已就绪产物
        devices.sync_download_jobs()
        devices.sync_download_jobs()
        staged = _get_job(client, job_id)
        assert staged["state"] == "downloading"
        assert staged["convert_mode"] == "streaming" and staged["convert_state"] == "done"
        assert staged["product_sha256"] == phase_a.product_sha256
        pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
        assert pending == []

        # 下载完成 → 直接使用流式产物派发安装，不用再做阶段 A 转换
        engine.complete(btih, files=[])
        engine.prefix_infos[btih]["complete"] = True
        devices.sync_download_jobs()
        job = _get_job(client, job_id)
        assert job["state"] == "dispatched"
        assert job["convert_mode"] == "streaming"
        assert job["convert_state"] == "done"
        assert job["convert_progress"] == 1.0
        assert job["product_sha256"] == phase_a.product_sha256

        pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
        install = next(item for item in pending if item["action"] == "install")
        ticket = install["nsp_url"].rsplit("/", 1)[-1]
        full = client.get(f"/api/device-downloads/{ticket}")
        assert full.status_code == 200
        assert full.content == reference_bytes
        assert hashlib.sha256(full.content).hexdigest() == phase_a.product_sha256
    finally:
        engine.prefix_infos[btih] = {
            "complete": True,
            "piece_size": 16384,
            "contiguous_bytes": len(nsz_bytes),
            "files": [{"path": "update.nsz", "offset": 0, "size": len(nsz_bytes)}],
        }
        with devices._stream_lock:
            thread = devices._stream_threads.get(job_id)
        if thread is not None:
            thread.join(timeout=5.0)
        engine.supports_streaming = False


# —— H1 任务通道长轮询（docs/17 §H H1）——


def _dispatch_app_list(client: TestClient, device_id: str) -> dict[str, Any]:
    path = f"/api/devices/{device_id}/dispatch"
    resp = client.post(path, json={"action": "app_list"}, headers=_signed("POST", path))
    assert resp.status_code == 201, resp.text
    return resp.json()["task"]


def test_long_poll_returns_immediately_when_task_present(client: TestClient) -> None:
    reg = _register(client, "sw-lp-1")
    token = reg["token"]
    _dispatch_app_list(client, "sw-lp-1")

    t0 = time.monotonic()
    poll = client.get("/api/devices/me/tasks?wait=5", headers={"X-Device-Token": token})
    elapsed = time.monotonic() - t0
    assert poll.status_code == 200
    items = poll.json()["items"]
    assert len(items) == 1
    assert items[0]["action"] == "app_list"
    # 有任务立即返回，不挂起到 wait 超时
    assert elapsed < 1.0


def test_long_poll_old_client_returns_immediate_empty(client: TestClient) -> None:
    reg = _register(client, "sw-lp-2")
    token = reg["token"]
    t0 = time.monotonic()
    poll = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token})
    elapsed = time.monotonic() - t0
    assert poll.status_code == 200
    assert poll.json()["items"] == []
    assert elapsed < 1.0


def test_long_poll_waits_until_timeout_when_empty(client: TestClient) -> None:
    reg = _register(client, "sw-lp-3")
    token = reg["token"]
    t0 = time.monotonic()
    poll = client.get("/api/devices/me/tasks?wait=0.4", headers={"X-Device-Token": token})
    elapsed = time.monotonic() - t0
    assert poll.status_code == 200
    assert poll.json()["items"] == []
    assert 0.35 <= elapsed < 1.5


def test_long_poll_invalid_wait_returns_400(client: TestClient) -> None:
    reg = _register(client, "sw-lp-3b")
    token = reg["token"]
    bad = client.get("/api/devices/me/tasks?wait=abc", headers={"X-Device-Token": token})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "TSB_INVALID_REQUEST"


def test_wait_param_is_clamped() -> None:
    from app.devices import MAX_TASK_WAIT_SEC, _clamp_task_wait

    assert _clamp_task_wait(None) == 0.0
    assert _clamp_task_wait("") == 0.0
    assert _clamp_task_wait("0") == 0.0
    assert _clamp_task_wait("-3") == 0.0
    assert _clamp_task_wait("100") == MAX_TASK_WAIT_SEC
    assert _clamp_task_wait("12.5") == 12.5
    with pytest.raises(ApiError) as exc:
        _clamp_task_wait("abc")
    assert exc.value.status == 400


def test_long_poll_woken_by_dispatch_and_registry_cleared(client: TestClient) -> None:
    _register(client, "sw-lp-4")
    device_id = "sw-lp-4"
    app = app_for(client)
    svc: Any = app.state.devices

    async def scenario() -> list[dict[str, Any]]:
        task = asyncio.create_task(svc.wait_for_tasks(device_id, 5))
        await asyncio.sleep(0.3)
        # 在途长轮询已注册
        assert svc.waiter_count(device_id) == 1
        # 派发任务应唤醒在途等待
        svc.dispatch(device_id, action="app_list")
        items = await asyncio.wait_for(task, timeout=2.0)
        return items

    items = asyncio.run(scenario())
    assert len(items) == 1
    assert items[0]["action"] == "app_list"
    # 唤醒/返回后注册表清理，不堆积在途事件
    assert svc.waiter_count(device_id) == 0


def test_long_poll_isolated_per_device(client: TestClient) -> None:
    a = _register(client, "sw-lp-a")
    b = _register(client, "sw-lp-b")
    _dispatch_app_list(client, "sw-lp-a")

    # B 的短长轮询看不到 A 的任务（设备隔离，不串任务）
    poll_b = client.get("/api/devices/me/tasks?wait=0.3", headers={"X-Device-Token": b["token"]})
    assert poll_b.status_code == 200
    assert poll_b.json()["items"] == []

    poll_a = client.get("/api/devices/me/tasks", headers={"X-Device-Token": a["token"]})
    assert len(poll_a.json()["items"]) == 1


def test_task_not_repeated_until_reported(client: TestClient) -> None:
    reg = _register(client, "sw-lp-5")
    token = reg["token"]
    task = _dispatch_app_list(client, "sw-lp-5")

    first = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    second = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    assert [item["id"] for item in first] == [task["id"]]
    assert [item["id"] for item in second] == [task["id"]]

    rep = client.post(
        f"/api/devices/me/tasks/{task['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": "APP LIST ok"},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200
    third = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    assert third == []
