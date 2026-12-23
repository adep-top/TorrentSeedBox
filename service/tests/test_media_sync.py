"""G3 设备媒体素材增量同步：单测覆盖（docs/17 §G G3）。

覆盖：首次同步归档与游标推进 / 增量幂等去重 / 重启恢复 / 离线·超时·空目录降级 /
超限跳过 / 重复触发保护 / 清理 confirmed 门禁且仅删平台副本 / 只读权限边界 /
路径穿越与符号链接拒绝 / 审计标签。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.db import connect
from tests.conftest import sign_headers
from tests.test_devices import _admin_post

_ALBUM_ROOT = "/emuMMC/SD00/Nintendo/Album"


def _signed(method: str, path: str, **extra: str) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers.update(extra)
    return headers


def _provision_online(client: TestClient, device_id: str = "switch-media") -> tuple[str, str]:
    created = _admin_post(client, "/api/devices", {"name": "媒体同步设备"}).json()
    dev = created["device"]
    token = created["token"]
    hb = client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle", "sd": 1},
        headers={"X-Device-Token": token},
    )
    assert hb.status_code == 200, hb.text
    return dev["device_id"], token


def _patch_ls(monkeypatch: Any, svc: Any, replies: dict[str, str]) -> None:
    """按内部任务 params.path 回包 LS 文本；未命中的路径返回空目录。"""

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any]:
        conn = connect(svc.settings.db_path)
        try:
            row = conn.execute("SELECT params FROM device_tasks WHERE id = ?", (tid,)).fetchone()
        finally:
            conn.close()
        path = ""
        if row is not None:
            try:
                path = str(json.loads(row["params"] or "{}").get("path") or "")
            except ValueError:
                path = ""
        msg = replies.get(path, "END")
        return {"id": tid, "state": "done", "result_msg": msg, "result_code": 0}

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)


def _upload_done(client: TestClient, token: str, tid: int, payload: bytes) -> None:
    sha = hashlib.sha256(payload).hexdigest()
    up = client.post(
        f"/api/devices/me/transfers/{tid}/upload?offset=0",
        content=payload,
        headers={"X-Device-Token": token},
    )
    assert up.status_code == 200, up.text
    rep = client.post(
        f"/api/devices/me/transfers/{tid}/report",
        json={"state": "done", "progress": len(payload), "size": len(payload), "sha256": sha},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text


def _media_status(client: TestClient, device_id: str) -> dict[str, Any]:
    resp = client.get(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("GET", f"/api/devices/{device_id}/media-sync"),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# —— 首次同步：归档新文件、推进游标、落清单与哈希 ——


def test_first_sync_archives_new_files_and_advances_cursor(
    client: TestClient, monkeypatch: Any
) -> None:
    device_id, token = _provision_online(client)
    svc = client.app.state.devices
    media = client.app.state.media_sync

    replies = {
        _ALBUM_ROOT: "D 2026\nEND",
        f"{_ALBUM_ROOT}/2026": "F photo.jpg 100\nF movie.mp4 200\nEND",
    }
    _patch_ls(monkeypatch, svc, replies)

    run = client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    assert run.status_code == 201, run.text

    # 第一轮：枚举 + 规划 + 创建上传传输（在途），状态保持 running。
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "running"
    items = {i["source_path"]: i for i in status["items"]}
    assert len(items) == 2
    for item in items.values():
        assert item["transfer_id"] > 0

    # 设备侧完成上传（模拟既有传输通道）。
    for item in items.values():
        _upload_done(client, token, item["transfer_id"], b"x" * item["size"])

    # 第二轮：收口归档、完成并推进游标。
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    assert status["last_cursor"] > 0
    assert status["summary"]["synced"] == 2
    archived = [i for i in status["items"] if i["state"] == "synced"]
    assert len(archived) == 2
    for item in archived:
        assert item["sha256"] and len(item["sha256"]) == 64
        assert item["sync_at"] > 0

    # 平台归档目录确有文件，且清单 rel_path 落在归档根内。
    archive = media._archive_root(device_id)
    files = [p for p in archive.rglob("*") if p.is_file()]
    assert len(files) == 2


# —— 增量：已归档且大小一致幂等跳过；仅新增文件被拉取 ——


def test_incremental_dedup_and_only_pulls_new(client: TestClient, monkeypatch: Any) -> None:
    device_id, token = _provision_online(client)
    svc = client.app.state.devices
    media = client.app.state.media_sync

    _patch_ls(monkeypatch, svc, {
        _ALBUM_ROOT: "F old.jpg 100\nEND",
    })
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    old = _media_status(client, device_id)["items"][0]
    _upload_done(client, token, old["transfer_id"], b"o" * 100)
    media.advance_device(device_id)
    assert _media_status(client, device_id)["state"] == "done"

    # 第二轮：旧文件保留，新增一张照片；旧文件不重复拉取。
    _patch_ls(monkeypatch, svc, {
        _ALBUM_ROOT: "F old.jpg 100\nF new.png 150\nEND",
    })
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    pending = [i for i in status["items"] if i["state"] == "pending"]
    assert [i["file_name"] for i in pending] == ["new.png"]
    old_item = next(i for i in status["items"] if i["file_name"] == "old.jpg")
    assert old_item["state"] == "synced"

    _upload_done(client, token, pending[0]["transfer_id"], b"n" * 150)
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    assert status["summary"]["synced"] == 2


# —— 重启恢复：running 中断后重建服务，凭清单继续，不重复枚举/拉取 ——


def test_restart_resumes_without_re_enumeration(client: TestClient, monkeypatch: Any) -> None:
    device_id, token = _provision_online(client)
    svc = client.app.state.devices
    media = client.app.state.media_sync

    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F a.jpg 80\nF b.jpg 80\nEND"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    items = _media_status(client, device_id)["items"]
    assert len(items) == 2

    # 模拟进程重启：新建一个 MediaSyncService 复用同一 SQLite 与归档目录。
    from app.media_sync import MediaSyncService

    media2 = MediaSyncService(media.settings, devices=svc)
    first = next(i for i in items if i["file_name"] == "a.jpg")
    _upload_done(client, token, first["transfer_id"], b"a" * 80)
    media2.advance_device(device_id)

    status = _media_status(client, device_id)
    assert status["state"] == "running"  # 第二个传输仍在途
    synced = [i for i in status["items"] if i["state"] == "synced"]
    assert len(synced) == 1

    second = next(i for i in status["items"] if i["file_name"] == "b.jpg")
    _upload_done(client, token, second["transfer_id"], b"b" * 80)
    media2.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    assert status["summary"]["synced"] == 2


# —— 降级：离线 / 超时 / 空目录，均不伪造素材 ——


def test_offline_start_rejected(client: TestClient) -> None:
    created = _admin_post(client, "/api/devices", {"name": "离线媒体设备"}).json()
    device_id = created["device"]["device_id"]
    resp = client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "TSB_DEVICE_OFFLINE"


def test_timeout_degrades_to_failed(client: TestClient, monkeypatch: Any) -> None:
    device_id, _ = _provision_online(client)
    svc = client.app.state.devices
    media = client.app.state.media_sync

    def _none(_tid: int, _deadline: float, _poll: float) -> None:
        return None

    monkeypatch.setattr(svc, "_wait_task_terminal", _none)
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "failed"
    assert status["error"] == "timeout"
    assert status["items"] == []


def test_empty_album_degrades(client: TestClient, monkeypatch: Any) -> None:
    device_id, _ = _provision_online(client)
    svc = client.app.state.devices
    media = client.app.state.media_sync
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "END"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "failed"
    assert status["error"] in ("album_not_found", "directory_not_found")


# —— 超限文件跳过（不占用传输额度） ——


def test_oversize_file_skipped(client: TestClient, monkeypatch: Any) -> None:
    device_id, _ = _provision_online(client)
    svc = client.app.state.devices
    media = client.app.state.media_sync
    huge = 64 * 1024 * 1024 + 1
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: f"F huge.jpg {huge}\nEND"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    item = status["items"][0]
    assert item["state"] == "skipped"
    assert item["error"] == "too_large"
    assert item["transfer_id"] == 0


# —— 重复触发保护：running 中再次触发 409 ——


def test_repeated_trigger_conflict(client: TestClient, monkeypatch: Any) -> None:
    device_id, _ = _provision_online(client)
    svc = client.app.state.devices
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F slow.jpg 50\nEND"})
    first = client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    assert first.status_code == 201
    media = client.app.state.media_sync
    media.advance_device(device_id)
    second = client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "TSB_SYNC_ALREADY_RUNNING"


# —— 清理：confirmed 门禁；仅删平台归档副本与清单，不产生任何设备侧写动作 ——


def test_cleanup_requires_confirmed_and_only_platform(client: TestClient, monkeypatch: Any) -> None:
    device_id, token = _provision_online(client)
    svc = client.app.state.devices
    media = client.app.state.media_sync
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F keep.jpg 90\nEND"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    item = _media_status(client, device_id)["items"][0]
    _upload_done(client, token, item["transfer_id"], b"k" * 90)
    media.advance_device(device_id)
    archive = media._archive_root(device_id)
    assert any(archive.rglob("*"))

    # 未 confirmed：400，归档不动。
    denied = client.post(
        f"/api/devices/{device_id}/media-sync/cleanup",
        json={},
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync/cleanup"),
    )
    assert denied.status_code == 400
    assert denied.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"
    assert any(archive.rglob("*"))

    confirmed = client.post(
        f"/api/devices/{device_id}/media-sync/cleanup",
        json={"confirmed": True},
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync/cleanup"),
    )
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["removed"] == 1
    assert "未删除设备原文件" in body["note"]

    # 平台归档与清单已清空；设备侧没有任何写/删任务（仅有枚举内部任务）。
    assert not archive.exists() or not any(archive.rglob("*"))
    status = _media_status(client, device_id)
    assert status["items"] == []
    assert status["state"] == "cleared"
    conn = connect(svc.settings.db_path)
    try:
        write_tasks = conn.execute(
            "SELECT COUNT(*) AS n FROM device_tasks WHERE device_id = ? AND action != 'fs_list'",
            (device_id,),
        ).fetchone()
    finally:
        conn.close()
    assert write_tasks["n"] == 0


# —— 权限边界：只读可查看/下载，写与清理 403；管理员可见可写 ——


def test_readonly_permission_boundary(client: TestClient, monkeypatch: Any) -> None:
    device_id, token = _provision_online(client)
    svc = client.app.state.devices
    media = client.app.state.media_sync
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F perm.jpg 70\nEND"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    item = _media_status(client, device_id)["items"][0]
    _upload_done(client, token, item["transfer_id"], b"p" * 70)
    media.advance_device(device_id)

    readonly = {"X-Adep-Email": "guest@example.test"}
    view = client.get(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("GET", f"/api/devices/{device_id}/media-sync", **readonly),
    )
    assert view.status_code == 200  # 只读可查看状态/清单

    run = client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync", **readonly),
    )
    assert run.status_code == 403

    cleanup = client.post(
        f"/api/devices/{device_id}/media-sync/cleanup",
        json={"confirmed": True},
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync/cleanup", **readonly),
    )
    assert cleanup.status_code == 403

    # 只读可下载已归档素材（沿用设备 VIEW 权限模型）。
    dl = client.get(
        f"/api/devices/{device_id}/media-sync/items/{item['id']}/download",
        headers=_signed("GET", f"/api/devices/{device_id}/media-sync/items/{item['id']}/download", **readonly),
    )
    assert dl.status_code == 200
    assert dl.content == b"p" * 70


# —— 路径穿越 / 符号链接：受控下载拒绝越界读取 ——


def test_path_traversal_and_symlink_rejected(client: TestClient, monkeypatch: Any, tmp_path: Path) -> None:
    device_id, _ = _provision_online(client)
    svc = client.app.state.devices
    media = client.app.state.media_sync
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F locked.jpg 40\nEND"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)

    # 直接构造一条越界 rel_path 清单记录（模拟不可信回包），下载必须 404。
    conn = connect(svc.settings.db_path)
    try:
        conn.execute(
            "UPDATE device_media_items SET rel_path = ?, state = 'synced' WHERE device_id = ?",
            ("../escape/evil.jpg", device_id),
        )
        conn.commit()
        row = conn.execute(
            "SELECT id FROM device_media_items WHERE device_id = ?", (device_id,)
        ).fetchone()
    finally:
        conn.close()

    bad = client.get(
        f"/api/devices/{device_id}/media-sync/items/{row['id']}/download",
        headers=_signed("GET", f"/api/devices/{device_id}/media-sync/items/{row['id']}/download"),
    )
    assert bad.status_code == 404

    # 归档目录下放置符号链接指向平台外文件，下载拒绝跟随。
    target_outside = tmp_path / "outside.bin"
    target_outside.write_bytes(b"secret")
    archive = media._archive_root(device_id)
    archive.mkdir(parents=True, exist_ok=True)
    link = archive / "link.jpg"
    os.symlink(target_outside, link)
    conn = connect(svc.settings.db_path)
    try:
        conn.execute(
            "UPDATE device_media_items SET rel_path = ? WHERE device_id = ?", ("link.jpg", device_id)
        )
        conn.commit()
    finally:
        conn.close()
    sym = client.get(
        f"/api/devices/{device_id}/media-sync/items/{row['id']}/download",
        headers=_signed("GET", f"/api/devices/{device_id}/media-sync/items/{row['id']}/download"),
    )
    assert sym.status_code == 404


# —— 审计：同步 / 清理 / 下载写入中文标签审计 ——


def test_audit_labels_recorded(client: TestClient, monkeypatch: Any) -> None:
    device_id, token = _provision_online(client)
    svc = client.app.state.devices
    media = client.app.state.media_sync
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F aud.jpg 60\nEND"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    item = _media_status(client, device_id)["items"][0]
    _upload_done(client, token, item["transfer_id"], b"a" * 60)
    media.advance_device(device_id)

    client.get(
        f"/api/devices/{device_id}/media-sync/items/{item['id']}/download",
        headers=_signed("GET", f"/api/devices/{device_id}/media-sync/items/{item['id']}/download"),
    )
    client.post(
        f"/api/devices/{device_id}/media-sync/cleanup",
        json={"confirmed": True},
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync/cleanup"),
    )

    logs = client.get("/api/audit-logs", headers=_signed("GET", "/api/audit-logs")).json()
    actions = {row["action"] for row in logs["items"]}
    assert "device.media_sync.run" in actions
    assert "device.media_sync.download" in actions
    assert "device.media_sync.cleanup" in actions
