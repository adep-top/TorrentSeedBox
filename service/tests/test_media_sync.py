"""G3 设备媒体素材增量同步：单测覆盖（docs/17 §G G3）。

覆盖：首次同步归档与游标推进 / 增量幂等去重 / 重启恢复 / 离线·超时·空目录降级 /
超限跳过 / 重复触发保护 / 清理 confirmed 门禁且仅删平台副本 / 只读权限边界 /
路径穿越与符号链接拒绝 / 审计标签。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app import media_sync as media_sync_mod
from app.db import connect
from tests.conftest import app_for, sign_headers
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


def _media(client: TestClient) -> Any:
    """取媒体同步服务并关闭后台驱动线程，让测试推进步骤确定（生产由 _kick_driver 驱动）。"""
    svc = app_for(client).state.media_sync
    svc._auto_driver = False
    return svc


# —— 首次同步：归档新文件、推进游标、落清单与哈希 ——


def test_first_sync_archives_new_files_and_advances_cursor(
    client: TestClient, monkeypatch: Any
) -> None:
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)

    replies = {
        _ALBUM_ROOT: "D 2026\nEND",
        f"{_ALBUM_ROOT}/2026": "F photo.jpg 100\nF movie.mp4 200\nEND",
    }
    _patch_ls(monkeypatch, svc, replies)

    run = client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    assert run.status_code == 202, run.text
    started = run.json()
    assert started["state"] == "running"
    assert started["queued"] is True
    assert started["subdir"] == ""
    assert started["limit"] == 50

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

    # 下载接口回归：字节与清单大小/SHA-256 一致（不依赖设备源文件）。
    for item in archived:
        dl = client.get(
            f"/api/devices/{device_id}/media-sync/items/{item['id']}/download",
            headers=_signed("GET", f"/api/devices/{device_id}/media-sync/items/{item['id']}/download"),
        )
        assert dl.status_code == 200, dl.text
        assert len(dl.content) == item["size"]
        assert hashlib.sha256(dl.content).hexdigest() == item["sha256"]


# —— 增量：已归档且大小一致幂等跳过；仅新增文件被拉取 ——


def test_incremental_dedup_and_only_pulls_new(client: TestClient, monkeypatch: Any) -> None:
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)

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
    svc = app_for(client).state.devices
    media = _media(client)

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
    svc = app_for(client).state.devices
    media = _media(client)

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


def test_empty_album_completes_with_zero(client: TestClient, monkeypatch: Any) -> None:
    """真实空目录（END 无条目）按正常完成处理，0 归档，不误报失败。"""
    device_id, _ = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "END"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    assert status["error"] == ""
    assert status["summary"]["synced"] == 0
    assert status["items"] == []


def test_timeout_then_failed_task_classifies_not_found(client: TestClient, monkeypatch: Any) -> None:
    """等待超时后回查：任务已终态失败（ERR 0x202）按目录不存在收口，不误记 timeout。"""
    device_id, _ = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any]:
        # 截止时仍未终态；回查前把任务落为 failed（设备侧回包迟到）。
        conn = connect(svc.settings.db_path)
        try:
            conn.execute(
                "UPDATE device_tasks SET state = 'failed', result_msg = 'ERR open 0x00000202' WHERE id = ?",
                (tid,),
            )
            conn.commit()
        finally:
            conn.close()
        return None

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "failed"
    assert status["error"] == "directory_not_found"


def test_enumeration_budget_in_safe_range() -> None:
    assert 45 <= media_sync_mod._ENUM_TIMEOUT_SEC <= 60
    assert media_sync_mod._ENUM_PER_CALL_SEC <= media_sync_mod._ENUM_TIMEOUT_SEC


def test_dead_root_cached_and_other_root_succeeds(client: TestClient, monkeypatch: Any) -> None:
    """首根目录不存在不阻塞次根；失效候选记入 album_unavailable（不计 dead_dirs），后续轮次不再探测。"""
    from dataclasses import replace

    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    media.settings = replace(
        media.settings,
        album_roots=(_ALBUM_ROOT, "/Nintendo/Album"),
    )
    second_root = "/Nintendo/Album"
    replies = {_ALBUM_ROOT: "ERR 0x202 NOT FOUND", second_root: "F real.jpg 80\nEND"}
    _patch_ls(monkeypatch, svc, replies)
    dispatched: list[str] = []
    orig_insert = svc._insert_internal_task

    def _insert(dev: str, action: str, params: dict[str, Any], title: str, internal: str = "media_sync") -> int:
        dispatched.append(str(params.get("path") or ""))
        return orig_insert(dev, action, params, title, internal=internal)

    monkeypatch.setattr(svc, "_insert_internal_task", _insert)

    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "running"
    # 命中次根；失效首根仅记入候选不可用，不计入 dead_dirs。
    assert status["album_root"] == second_root
    assert status["summary"]["album_root"] == second_root
    assert _ALBUM_ROOT in status["summary"]["album_unavailable"]
    assert status["progress"]["dead_dirs"] == 0
    assert _ALBUM_ROOT in dispatched and second_root in dispatched

    item = status["items"][0]
    _upload_done(client, token, item["transfer_id"], b"x" * item["size"])
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    assert status["summary"]["synced"] == 1

    # 第二轮：已确认不可用的候选根不再下发枚举任务；选中根由游标复用。
    dispatched.clear()
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    assert _ALBUM_ROOT not in dispatched


def test_missing_directory_degrades_to_failed(client: TestClient, monkeypatch: Any) -> None:
    """目录不存在（ERR 0x202）才落 failed 并记录原因。"""
    device_id, _ = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "ERR 0x202 NOT FOUND"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "failed"
    assert status["error"] == "directory_not_found"
    assert status["items"] == []


# —— 超限文件跳过（不占用传输额度） ——


def test_oversize_file_skipped(client: TestClient, monkeypatch: Any) -> None:
    device_id, _ = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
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
    svc = app_for(client).state.devices
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F slow.jpg 50\nEND"})
    first = client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    assert first.status_code == 202
    media = _media(client)
    media.advance_device(device_id)
    second = client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "TSB_SYNC_ALREADY_RUNNING"


# —— subdir / limit：小范围枚举与单轮上限，路径穿越与越界 limit 拒绝 ——


def test_subdir_and_limit_restrict_plan(client: TestClient, monkeypatch: Any) -> None:
    device_id, _ = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    pinned = f"{_ALBUM_ROOT}/2026/12"
    _patch_ls(monkeypatch, svc, {pinned: "F a.jpg 100\nF b.jpg 120\nF c.jpg 140\nEND"})

    run = client.post(
        f"/api/devices/{device_id}/media-sync",
        json={"subdir": "2026/12", "limit": 2},
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    assert run.status_code == 202, run.text
    body = run.json()
    assert body["subdir"] == "2026/12"
    assert body["limit"] == 2

    media.advance_device(device_id)
    status = _media_status(client, device_id)
    pending = [i for i in status["items"] if i["state"] == "pending"]
    skipped = [i for i in status["items"] if i["state"] == "skipped"]
    assert len(pending) == 2
    assert len(skipped) == 1
    assert skipped[0]["error"] == "file_limit"
    # 枚举只打过 pinned 子目录，未扫相册根。
    conn = connect(svc.settings.db_path)
    try:
        paths = [
            r["params"] for r in conn.execute(
                "SELECT params FROM device_tasks WHERE device_id = ? AND action = 'fs_list'",
                (device_id,),
            ).fetchall()
        ]
    finally:
        conn.close()
    assert paths, "应有只读 fs_list 内部任务"
    for raw in paths:
        assert json.loads(raw)["path"] == pinned


def test_subdir_traversal_and_limit_rejected(client: TestClient, monkeypatch: Any) -> None:
    device_id, _ = _provision_online(client)
    svc = app_for(client).state.devices
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F a.jpg 100\nEND"})

    bad_subdirs = ["../secret", "/emuMMC/SD00/Nintendo/Album", "a/../../b", "a\\..\\b"]
    for bad in bad_subdirs:
        resp = client.post(
            f"/api/devices/{device_id}/media-sync",
            json={"subdir": bad},
            headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
        )
        assert resp.status_code == 400, f"subdir={bad} -> {resp.text}"
        assert resp.json()["error"]["code"] == "TSB_INVALID_REQUEST"

    for bad_limit in (60, 0, -1, "abc"):
        resp = client.post(
            f"/api/devices/{device_id}/media-sync",
            json={"limit": bad_limit},
            headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
        )
        assert resp.status_code == 400, f"limit={bad_limit} -> {resp.text}"

    # 非法参数不产生任何内部任务。
    conn = connect(svc.settings.db_path)
    try:
        n = conn.execute(
            "SELECT COUNT(*) AS n FROM device_tasks WHERE device_id = ?", (device_id,)
        ).fetchone()["n"]
    finally:
        conn.close()
    assert n == 0


def test_slow_enumeration_within_budget_completes(client: TestClient, monkeypatch: Any) -> None:
    """回包慢但落在放宽后的枚举预算内：正常完成，不得误报超时失败。"""
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)

    def _slow_wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any]:
        time.sleep(0.3)
        conn = connect(svc.settings.db_path)
        try:
            row = conn.execute("SELECT params FROM device_tasks WHERE id = ?", (tid,)).fetchone()
        finally:
            conn.close()
        path = json.loads(row["params"] or "{}").get("path") if row else ""
        msg = "F slow.jpg 80\nEND" if path == _ALBUM_ROOT else "END"
        return {"id": tid, "state": "done", "result_msg": msg, "result_code": 0}

    monkeypatch.setattr(svc, "_wait_task_terminal", _slow_wait)
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "running"  # 传输在途
    item = status["items"][0]
    _upload_done(client, token, item["transfer_id"], b"s" * 80)
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    assert status["error"] == ""
    assert status["summary"]["synced"] == 1


def test_permission_denied_classified(client: TestClient, monkeypatch: Any) -> None:
    device_id, _ = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "ERR 0x203 EACCES DENIED"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "failed"
    assert status["error"] == "permission_denied"


# —— 清理：confirmed 门禁；仅删平台归档副本与清单，不产生任何设备侧写动作 ——


def test_cleanup_requires_confirmed_and_only_platform(client: TestClient, monkeypatch: Any) -> None:
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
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
    svc = app_for(client).state.devices
    media = _media(client)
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
    svc = app_for(client).state.devices
    media = _media(client)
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
    svc = app_for(client).state.devices
    media = _media(client)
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


# —— H2：分层异步枚举 / 分片游标 / 断点续跑 / 进度字段 ——


def _capture_ls_paths(monkeypatch: Any, svc: Any) -> list[str]:
    """记录 fs_list 内部任务的目标路径（按下发顺序）。"""
    called: list[str] = []
    orig_insert = svc._insert_internal_task

    def _insert(
        dev: str, action: str, params: dict[str, Any], title: str,
        internal: str = "media_sync",
    ) -> int:
        called.append(str(params.get("path") or ""))
        return orig_insert(dev, action, params, title, internal=internal)

    monkeypatch.setattr(svc, "_insert_internal_task", _insert)
    return called


_TREE_REPLIES = {
    _ALBUM_ROOT: "D 2020\nD 2021\nEND",
    f"{_ALBUM_ROOT}/2020": "D 10\nEND",
    f"{_ALBUM_ROOT}/2020/10": "D 17\nEND",
    f"{_ALBUM_ROOT}/2020/10/17": "F a.jpg 80\nEND",
    f"{_ALBUM_ROOT}/2021": "END",
}


def test_full_sync_layered_walk_year_month_day(client: TestClient, monkeypatch: Any) -> None:
    """全量模式按 根 → 年 → 月 → 日 分层展开，每目录独立 LS，空年目录 visited 跳过。"""
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _patch_ls(monkeypatch, svc, _TREE_REPLIES)
    called = _capture_ls_paths(monkeypatch, svc)

    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    item = status["items"][0]
    _upload_done(client, token, item["transfer_id"], b"a" * 80)
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"

    assert called == [
        _ALBUM_ROOT,
        f"{_ALBUM_ROOT}/2020",
        f"{_ALBUM_ROOT}/2020/10",
        f"{_ALBUM_ROOT}/2020/10/17",
        f"{_ALBUM_ROOT}/2021",
    ]
    prog = status["progress"]
    assert prog["stage"] == "done"
    assert prog["dirs_enumerated"] == 5
    assert prog["files_seen"] == 1
    assert prog["files_pulled"] == 1
    assert prog["bytes_pulled"] == 80
    assert prog["current_subdir"] == "2020/10/17"
    assert prog["cursor"] > 0


def test_shard_budget_persisted_cursor_resumes(client: TestClient, monkeypatch: Any) -> None:
    """单分片目录数受限：队列持久化在 DB，跨片续跑，已访问目录不重复枚举。"""
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _patch_ls(monkeypatch, svc, _TREE_REPLIES)
    called = _capture_ls_paths(monkeypatch, svc)

    orig_limit = media_sync_mod._ENUM_TICK_DIRS
    media_sync_mod._ENUM_TICK_DIRS = 1  # 每片只展开 1 个目录，强制跨多片推进
    try:
        client.post(
            f"/api/devices/{device_id}/media-sync",
            headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
        )
        terminal = None
        for _ in range(16):
            media.advance_device(device_id)
            terminal = _media_status(client, device_id)
            for item in terminal["items"]:
                if item["state"] == "pending" and item["transfer_id"] > 0:
                    _upload_done(client, token, item["transfer_id"], b"a" * 80)
            if terminal["state"] in ("done", "failed") and terminal["pending_count"] == 0:
                break
        assert terminal["state"] == "done"
        # visited 目录不重复下发 LS；队列在游标中排空。
        assert len(called) == len(set(called))
        assert terminal["progress"]["dirs_queued"] == 0

        conn = connect(svc.settings.db_path)
        try:
            row = conn.execute(
                "SELECT walk_cursor FROM device_media_sync WHERE device_id = ?", (device_id,)
            ).fetchone()
        finally:
            conn.close()
        walk = json.loads(str(row["walk_cursor"] or "{}"))
        assert walk["queue"] == []
        assert walk["stage"] == "done"
        assert walk["dirs_enumerated"] == 5
    finally:
        media_sync_mod._ENUM_TICK_DIRS = orig_limit


def test_restart_resumes_walk_without_re_enumeration(client: TestClient, monkeypatch: Any) -> None:
    """进程重启后凭 walk 游标续跑：已访问目录不重复 LS，在途传输继续收口。"""
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _patch_ls(monkeypatch, svc, _TREE_REPLIES)
    called = _capture_ls_paths(monkeypatch, svc)

    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    after_first = len(called)
    assert after_first > 0

    # 模拟进程重启：新建服务复用同一 SQLite 与归档目录，游标从 walk_cursor 恢复。
    from app.media_sync import MediaSyncService

    media2 = MediaSyncService(media.settings, devices=svc)
    media2.advance_device(device_id)
    status = _media_status(client, device_id)
    # 重启后不重复枚举已访问目录（新 LS 只可能来自尚未访问的队列）。
    assert len(called) == after_first or set(called[after_first:]).isdisjoint(set(called[:after_first]))

    item = next(i for i in status["items"] if i["state"] != "synced")
    _upload_done(client, token, item["transfer_id"], b"a" * 80)
    media2.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    assert status["progress"]["files_pulled"] == 1


def test_empty_dirs_visited_not_re_probed_next_round(client: TestClient, monkeypatch: Any) -> None:
    """空目录列举一次即入 visited；第二轮再次触发不回扫空目录。"""
    device_id, _ = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _patch_ls(monkeypatch, svc, {
        _ALBUM_ROOT: "D empty_year\nEND",
        f"{_ALBUM_ROOT}/empty_year": "END",
    })
    called = _capture_ls_paths(monkeypatch, svc)
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    assert status["summary"]["synced"] == 0

    # 第二轮：已知空目录进入缓存，不再下发 LS（仅回扫相册根本身）。
    called.clear()
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    assert f"{_ALBUM_ROOT}/empty_year" not in called
    assert _ALBUM_ROOT in called


def test_non_base_transient_failure_isolated_and_continues(client: TestClient, monkeypatch: Any) -> None:
    """非基目录瞬时失败记入 failed_dirs 隔离，不阻塞其余目录素材归档。"""
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    replies = {
        _ALBUM_ROOT: "D 2020\nEND",
        f"{_ALBUM_ROOT}/2020": "D 10\nD 11\nEND",
        f"{_ALBUM_ROOT}/2020/10": "ERR 0x00000202 timeout",
        f"{_ALBUM_ROOT}/2020/11": "F b.jpg 90\nEND",
    }

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any] | None:
        conn = connect(svc.settings.db_path)
        try:
            row = conn.execute("SELECT params FROM device_tasks WHERE id = ?", (tid,)).fetchone()
        finally:
            conn.close()
        path = json.loads(row["params"] or "{}").get("path") if row else ""
        if path == f"{_ALBUM_ROOT}/2020/10":
            return None  # 超时未终态
        return {"id": tid, "state": "done", "result_msg": replies.get(path, "END"), "result_code": 0}

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    item = next(i for i in status["items"] if i["state"] == "pending")
    _upload_done(client, token, item["transfer_id"], b"b" * 90)
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    assert status["progress"]["files_pulled"] == 1
    assert status["progress"]["failed_dirs"] >= 1


def test_transient_timeout_retried_once_then_succeeds(client: TestClient, monkeypatch: Any) -> None:
    """H2 真机回归：设备单次 LS 超时（设备异步通道 3–19s）在游标里重试一轮，不应直接判整体失败。"""
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    replies = {
        _ALBUM_ROOT: "D 2020\nEND",
        f"{_ALBUM_ROOT}/2020": "D 10\nEND",
        f"{_ALBUM_ROOT}/2020/10": "F pic.jpg 123\nEND",
    }
    attempts = {"n": 0}

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any] | None:
        conn = connect(svc.settings.db_path)
        try:
            row = conn.execute("SELECT params FROM device_tasks WHERE id = ?", (tid,)).fetchone()
        finally:
            conn.close()
        path = json.loads(row["params"] or "{}").get("path") if row else ""
        if path == f"{_ALBUM_ROOT}/2020/10":
            attempts["n"] += 1
            if attempts["n"] == 1:
                return None  # 首次超时（游标重试）
        return {"id": tid, "state": "done", "result_msg": replies.get(path, "END"), "result_code": 0}

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert attempts["n"] >= 2, "瞬时超时应重试一轮"
    item = next(i for i in status["items"] if i["state"] == "pending")
    _upload_done(client, token, item["transfer_id"], b"x" * 123)
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    assert status["progress"]["files_pulled"] == 1
    assert status["progress"]["failed_dirs"] == 0


def test_full_sync_idempotent_no_repeat_transfers(client: TestClient, monkeypatch: Any) -> None:
    """全量重复触发：已归档且大小一致幂等跳过，不产生新传输。"""
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _patch_ls(monkeypatch, svc, _TREE_REPLIES)
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    item = _media_status(client, device_id)["items"][0]
    _upload_done(client, token, item["transfer_id"], b"a" * 80)
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"

    conn = connect(svc.settings.db_path)
    try:
        before = conn.execute(
            "SELECT COUNT(*) AS n FROM device_transfers WHERE device_id = ?", (device_id,)
        ).fetchone()["n"]
    finally:
        conn.close()

    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["state"] == "done"
    conn = connect(svc.settings.db_path)
    try:
        after = conn.execute(
            "SELECT COUNT(*) AS n FROM device_transfers WHERE device_id = ?", (device_id,)
        ).fetchone()["n"]
    finally:
        conn.close()
    assert after == before  # 幂等去重：无新传输


def test_progress_fields_present_on_idle(client: TestClient) -> None:
    """空闲态进度字段一次设计到位，供 H4 前端消费。"""
    device_id, _ = _provision_online(client)
    status = _media_status(client, device_id)
    prog = status["progress"]
    for field in (
        "stage", "dirs_enumerated", "dirs_queued", "current_subdir",
        "files_seen", "files_pulled", "bytes_pulled", "cursor",
        "started_at", "elapsed_sec", "dead_dirs", "failed_dirs",
    ):
        assert field in prog, f"缺少进度字段 {field}"
    assert status["stage"] == "idle"
    assert prog["files_pulled"] == 0
    assert prog["bytes_pulled"] == 0


# —— H2 补充：兜底推进 / 在途驱动去重 / 线程生命周期 / 游标跨片持久化 / 清理清游标 ——


def test_advance_all_drives_running_device_without_driver(client: TestClient, monkeypatch: Any) -> None:
    """无在途驱动线程时，advance_all 兜底推进一轮 running 设备（重启后恢复路径）。"""
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)  # auto_driver=False
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F m.jpg 70\nEND"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_all()  # 兜底：应替缺失的驱动线程推进分片
    status = _media_status(client, device_id)
    item = status["items"][0]
    assert item["transfer_id"] > 0
    assert status["state"] == "running"

    _upload_done(client, token, item["transfer_id"], b"m" * 70)
    media.advance_all()
    assert _media_status(client, device_id)["state"] == "done"


def test_advance_all_skips_device_with_live_driver(client: TestClient, monkeypatch: Any) -> None:
    """已有在途驱动线程时，advance_all 不重复抢占推进（避免双驱动并发派发）。"""
    device_id, _ = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F m.jpg 70\nEND"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )

    ev = threading.Event()
    live = threading.Thread(target=ev.wait)
    live.start()
    media._driver_threads[device_id] = live
    calls: list[str] = []
    media.advance_device = lambda dev: calls.append(dev)  # type: ignore[method-assign]
    try:
        media.advance_all()
    finally:
        ev.set()
        live.join()
    assert calls == []  # 在途线程未被兜底路径重复推进


def test_driver_thread_starts_and_exits_after_done(client: TestClient, monkeypatch: Any) -> None:
    """start_sync 起后台守护线程；终态后线程自行退出并摘除记录，不留悬挂线程。"""
    device_id, token = _provision_online(client)
    app = app_for(client)
    svc = app.state.devices
    media = app.state.media_sync
    media._auto_driver = True
    monkeypatch.setattr(media_sync_mod, "_DRIVER_POLL_SEC", 0.05)
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F m.jpg 70\nEND"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    assert media._has_live_driver(device_id)

    terminal = None
    for _ in range(60):
        terminal = _media_status(client, device_id)
        for it in terminal["items"]:
            if it["state"] == "pending" and it["transfer_id"] > 0:
                _upload_done(client, token, it["transfer_id"], b"m" * 70)
        media.advance_device(device_id)
        if terminal["state"] in ("done", "failed") and terminal["pending_count"] == 0:
            break
        time.sleep(0.05)

    for _ in range(40):
        if not media._has_live_driver(device_id):
            break
        time.sleep(0.05)
    assert not media._has_live_driver(device_id)
    assert terminal is not None and terminal["state"] == "done"


def test_walk_cursor_queue_persists_mid_walk(client: TestClient, monkeypatch: Any) -> None:
    """分片预算内未展开目录持久化在 walk_cursor；进度 dirs_queued 与游标队列一致。"""
    device_id, _ = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _patch_ls(monkeypatch, svc, _TREE_REPLIES)
    orig_budget = media_sync_mod._ENUM_TICK_DIRS
    media_sync_mod._ENUM_TICK_DIRS = 1  # 每片仅展开 1 目录，强制队列跨片
    try:
        client.post(
            f"/api/devices/{device_id}/media-sync",
            headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
        )
        media.advance_device(device_id)
        conn = connect(svc.settings.db_path)
        try:
            row = conn.execute(
                "SELECT walk_cursor FROM device_media_sync WHERE device_id = ?", (device_id,)
            ).fetchone()
        finally:
            conn.close()
        walk = json.loads(str(row["walk_cursor"] or "{}"))
        assert walk["queue"], "分片预算内剩余目录应持久化在游标队列中"
        assert walk["stage"] == "enumerating"
        prog = _media_status(client, device_id)["progress"]
        assert prog["stage"] == "enumerating"
        assert prog["dirs_queued"] == len(walk["queue"])
        assert prog["dirs_enumerated"] >= 1
    finally:
        media_sync_mod._ENUM_TICK_DIRS = orig_budget


def test_cleanup_resets_walk_cursor(client: TestClient, monkeypatch: Any) -> None:
    """清理平台副本后 walk_cursor 一并清零，新一轮重新初始化遍历。"""
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _patch_ls(monkeypatch, svc, {_ALBUM_ROOT: "F c.jpg 60\nEND"})
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    item = _media_status(client, device_id)["items"][0]
    _upload_done(client, token, item["transfer_id"], b"c" * 60)
    media.advance_device(device_id)

    conn = connect(svc.settings.db_path)
    try:
        before = conn.execute(
            "SELECT walk_cursor FROM device_media_sync WHERE device_id = ?", (device_id,)
        ).fetchone()
    finally:
        conn.close()
    assert json.loads(str(before["walk_cursor"]))["stage"] == "done"

    client.post(
        f"/api/devices/{device_id}/media-sync/cleanup",
        json={"confirmed": True},
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync/cleanup"),
    )
    conn = connect(svc.settings.db_path)
    try:
        after = conn.execute(
            "SELECT walk_cursor FROM device_media_sync WHERE device_id = ?", (device_id,)
        ).fetchone()
    finally:
        conn.close()
    assert str(after["walk_cursor"]) == "{}"
    assert _media_status(client, device_id)["state"] == "cleared"


# —— G3 收口：相册根探测 / 可配置 / 候选失效不计 dead_dirs / 旧游标兼容 ——


def _two_root_settings(media: Any) -> None:
    """双候选根配置：emuMMC 在前（死根），/Nintendo/Album 在后（真机有效根）。"""
    from dataclasses import replace

    media.settings = replace(
        media.settings,
        album_roots=("/emuMMC/SD00/Nintendo/Album", "/Nintendo/Album"),
    )


def test_album_root_probe_written_to_cursor_and_summary(client: TestClient, monkeypatch: Any) -> None:
    """首选根缺失时自动选第二候选；命中根写入游标/汇总，候选不可用不计 dead_dirs。"""
    from dataclasses import replace

    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    media.settings = replace(
        media.settings,
        album_roots=("/emuMMC/SD00/Nintendo/Album", "/Nintendo/Album"),
    )
    alive_root = "/Nintendo/Album"
    _patch_ls(monkeypatch, svc, {
        _ALBUM_ROOT: "ERR 0x202 NOT FOUND",
        alive_root: "F pic.jpg 90\nEND",
    })

    run = client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    assert run.status_code == 202, run.text
    media.advance_device(device_id)
    status = _media_status(client, device_id)

    assert status["album_root"] == alive_root
    assert status["album_roots"] == ["/emuMMC/SD00/Nintendo/Album", alive_root]
    assert status["summary"]["album_root"] == alive_root
    assert status["summary"]["album_unavailable"] == [_ALBUM_ROOT]
    assert status["progress"]["dead_dirs"] == 0
    assert status["progress"]["failed_dirs"] == 0

    # 游标持久化：选中根与候选不可用均落在 walk_cursor / summary JSON。
    conn = connect(svc.settings.db_path)
    try:
        row = conn.execute(
            "SELECT walk_cursor, last_summary FROM device_media_sync WHERE device_id = ?",
            (device_id,),
        ).fetchone()
    finally:
        conn.close()
    walk = json.loads(str(row["walk_cursor"] or "{}"))
    summary = json.loads(str(row["last_summary"] or "{}"))
    assert walk["album_root"] == alive_root
    assert walk["candidate_dead"] == [_ALBUM_ROOT]
    assert summary["album_root"] == alive_root
    assert summary["album_unavailable"] == [_ALBUM_ROOT]

    item = status["items"][0]
    _upload_done(client, token, item["transfer_id"], b"p" * item["size"])
    media.advance_device(device_id)
    assert _media_status(client, device_id)["state"] == "done"


def test_restart_recovery_reuses_album_root_without_reprobe(client: TestClient, monkeypatch: Any) -> None:
    """重启/新一轮复用游标命中根：失效候选不再被探测，dead_dirs 不增加。"""
    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _two_root_settings(media)
    alive_root = "/Nintendo/Album"
    _patch_ls(monkeypatch, svc, {
        _ALBUM_ROOT: "ERR 0x202 NOT FOUND",
        alive_root: "F pic.jpg 90\nEND",
    })
    dispatched: list[str] = []
    orig_insert = svc._insert_internal_task

    def _insert(dev: str, action: str, params: dict[str, Any], title: str, internal: str = "media_sync") -> int:
        dispatched.append(str(params.get("path") or ""))
        return orig_insert(dev, action, params, title, internal=internal)

    monkeypatch.setattr(svc, "_insert_internal_task", _insert)

    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    item = _media_status(client, device_id)["items"][0]
    _upload_done(client, token, item["transfer_id"], b"p" * item["size"])
    media.advance_device(device_id)
    assert _media_status(client, device_id)["state"] == "done"

    # 模拟进程重启：新服务实例复用同一 SQLite 与归档目录。
    from app.media_sync import MediaSyncService

    media2 = MediaSyncService(media.settings, devices=svc)
    dispatched.clear()
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media2.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["album_root"] == alive_root
    assert status["progress"]["dead_dirs"] == 0
    # 重启后未再探测失效候选根。
    assert _ALBUM_ROOT not in dispatched
    assert alive_root in dispatched


def test_selected_root_later_failure_falls_back_to_next_candidate(client: TestClient, monkeypatch: Any) -> None:
    """选中根后续枚举失效（不存在/无权限）：回落下一候选并记录原因，不记 dead_dirs 噪声。"""
    device_id, _ = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    _two_root_settings(media)
    alive_root = "/Nintendo/Album"
    calls = {"n": 0}

    def _wait(tid: int, _deadline: float, _poll: float) -> dict[str, Any]:
        conn = connect(svc.settings.db_path)
        try:
            row = conn.execute("SELECT params FROM device_tasks WHERE id = ?", (tid,)).fetchone()
        finally:
            conn.close()
        path = json.loads(row["params"] or "{}").get("path") if row else ""
        calls["n"] += 1
        if path == _ALBUM_ROOT:
            return {"id": tid, "state": "failed", "result_msg": "ERR open 0x00000202", "result_code": 0}
        # 次根首次（探测）回包年目录；该年目录回包为空，直接排空。
        return {"id": tid, "state": "done", "result_msg": "END", "result_code": 0}

    monkeypatch.setattr(svc, "_wait_task_terminal", _wait)
    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["album_root"] == alive_root
    assert status["summary"]["album_unavailable"] == [_ALBUM_ROOT]
    assert status["progress"]["dead_dirs"] == 0
    assert status["state"] in ("done", "empty") or status["progress"]["files_seen"] == 0


def test_album_roots_config_validation() -> None:
    """配置覆盖生效；非法配置（空/相对/穿越/非白名单前缀/类型错误）整体回退默认。"""
    from app.config import DEFAULT_ALBUM_ROOTS, _parse_album_roots

    assert _parse_album_roots(None) == DEFAULT_ALBUM_ROOTS
    assert _parse_album_roots(["/Nintendo/Album"]) == ("/Nintendo/Album",)
    assert _parse_album_roots("/Nintendo/Album,/emuMMC/SD00/Nintendo/Album") == DEFAULT_ALBUM_ROOTS
    # 去重保序。
    assert _parse_album_roots(["/Nintendo/Album", "/Nintendo/Album"]) == ("/Nintendo/Album",)
    for bad in (
        "",
        "emuMMC/SD00/Nintendo/Album",
        ["/Nintendo/../etc"],
        ["/Nintendo/./Album"],
        ["/etc/foo"],
        [""],
        123,
        ["/Nintendo/Album", "/relative/path"],
    ):
        assert _parse_album_roots(bad) == DEFAULT_ALBUM_ROOTS, f"应回退默认: {bad!r}"


def test_legacy_cursor_without_album_root_keys_compatible(client: TestClient, monkeypatch: Any) -> None:
    """旧游标（无 album_root / candidate_dead 字段）向后兼容：默认空值后正常探测归档。"""
    from dataclasses import replace

    device_id, token = _provision_online(client)
    svc = app_for(client).state.devices
    media = _media(client)
    alive_root = "/Nintendo/Album"
    media.settings = replace(media.settings, album_roots=(alive_root,))
    _patch_ls(monkeypatch, svc, {alive_root: "F old.jpg 70\nEND"})

    client.post(
        f"/api/devices/{device_id}/media-sync",
        headers=_signed("POST", f"/api/devices/{device_id}/media-sync"),
    )
    # 用旧版游标 JSON 覆盖（G3 收口前的字段集合），模拟历史库恢复。
    legacy_walk = {
        "initialized": True,
        "mode": "full",
        "bases": [alive_root],
        "queue": [alive_root],
        "visited": [],
        "dead": [],
        "known_empty": [],
        "failed_dirs": [],
        "attempts": {},
        "stage": "enumerating",
        "dirs_enumerated": 0,
        "current_subdir": "",
        "files_seen": 0,
        "started_at": 0,
        "last_reason": "",
    }
    conn = connect(svc.settings.db_path)
    try:
        conn.execute(
            "UPDATE device_media_sync SET walk_cursor = ? WHERE device_id = ?",
            (json.dumps(legacy_walk, ensure_ascii=False), device_id),
        )
        conn.commit()
    finally:
        conn.close()

    media.advance_device(device_id)
    status = _media_status(client, device_id)
    assert status["album_root"] == alive_root
    item = status["items"][0]
    _upload_done(client, token, item["transfer_id"], b"o" * item["size"])
    media.advance_device(device_id)
    assert _media_status(client, device_id)["state"] == "done"


def test_idle_status_exposes_album_roots(client: TestClient) -> None:
    """空闲态状态接口透出候选根清单（前端相册浏览器回落口径）。"""
    device_id, _ = _provision_online(client)
    status = _media_status(client, device_id)
    assert isinstance(status["album_roots"], list) and status["album_roots"]
    assert status["album_root"] == ""
