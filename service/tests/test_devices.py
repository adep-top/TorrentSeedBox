from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.engine import FakeTorrentEngine
from app.main import create_app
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
    assert f"tsb-switch-{device_id}/remote.conf" in names
    assert f"tsb-switch-{device_id}/SHA256SUMS.txt" in names
    assert f"tsb-switch-{device_id}/安装说明.txt" in names
    assert f"token={token}" in archive.read(f"tsb-switch-{device_id}/remote.conf").decode()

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
    rotated = client.post(rp, headers=_signed("POST", rp))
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
    rotated = client.post(rp, headers=_signed("POST", rp))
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
        assert f"tsb-switch-{device_id}/tseed-sysmodule.nsp" in names
        assert f"tsb-switch-{device_id}/install_sdcard.py" in names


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
    assert r_album.json()["task"]["command"] == "LS /emuMMC/SD00/Nintendo/Album"

    items = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    commands = [item["command"] for item in items]
    assert "APP LIST" in commands and "REBOOT" in commands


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

    stats = client.app.state.devices.sync_download_jobs()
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
