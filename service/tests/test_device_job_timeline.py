"""I1 安装/下载任务五阶段时间线（docs/17 §I I1）：视图口径、派生兜底、失败原因/重试、权限门禁。"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from tests.conftest import app_for, sign_headers
from tests.nsz_fixture import write_nsz

_ADMIN = "adep@foxmail.com"
_GUEST = "guest@example.test"


def _headers(method: str, path: str, email: str = _ADMIN) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers["X-Adep-Email"] = email
    return headers


def _register(client: TestClient, device_id: str) -> dict[str, Any]:
    resp = client.post(
        "/api/devices/register",
        json={"device_id": device_id, "hostname": "emu-switch", "firmware": "v48"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _seed_nsp_job(client: TestClient, settings: Settings, engine: Any, device_id: str) -> dict[str, Any]:
    """跑通「下载完成 → 派发 → 安装 done」直通 NSP 链路，返回 job_id。"""
    reg = _register(client, device_id)
    token = reg["token"]
    btih = "e" * 40
    resp = client.post(
        f"/api/devices/{device_id}/magnet",
        json={"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "Timeline Game", "title_id": "010081a00ee62000"},
        headers=_headers("POST", f"/api/devices/{device_id}/magnet"),
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["job"]["id"]

    save_dir = settings.data_root / "data" / btih
    save_dir.mkdir(parents=True, exist_ok=True)
    payload = b"NSP-TIMELINE-DATA-" * 100
    (save_dir / "demo.nsp").write_bytes(payload)
    engine.set_snapshot(btih, has_metadata=True, name="Timeline Game")
    engine.complete(btih, files=[])
    app = app_for(client)
    stats = app.state.devices.sync_download_jobs()
    assert stats["dispatched"] == 1, stats

    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token})
    install = next(item for item in pending.json()["items"] if item["action"] == "install")
    done = client.post(
        f"/api/devices/me/tasks/{install['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": "PUSH dl=1200 1200 install rc=0 ok"},
        headers={"X-Device-Token": token},
    )
    assert done.status_code == 200, done.text
    return {"job_id": job_id, "payload": payload, "task_id": install["id"]}


def _timeline(client: TestClient, job_id: int, email: str = _ADMIN) -> Any:
    return client.get(
        f"/api/device-download-jobs/{job_id}/timeline",
        headers=_headers("GET", f"/api/device-download-jobs/{job_id}/timeline", email),
    )


def test_timeline_full_chain_five_stages_with_derived_markers(
    client: TestClient, settings: Settings, engine: Any
) -> None:
    seeded = _seed_nsp_job(client, settings, engine, "switch-tl-ok")
    job_id = seeded["job_id"]

    resp = _timeline(client, job_id)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["job"]["id"] == job_id
    assert body["job"]["state"] == "done"
    assert body["job"]["created_at"] is not None
    assert [s["stage"] for s in body["stages"]] == ["download", "convert", "dispatch", "install", "cleanup"]
    by = {s["stage"]: s for s in body["stages"]}

    # download：真实字节、区间可算耗时/速率；结束锚点派生（无 finish 事件），derived=true
    dl = by["download"]
    assert dl["status"] == "ok"
    assert dl["started_at"] is not None
    assert dl["finished_at"] is not None
    assert isinstance(dl["bytes"], int) and dl["bytes"] >= 0
    assert dl["duration_ms"] is not None and dl["duration_ms"] >= 0
    assert isinstance(dl["derived"], bool) and dl["derived"] is True
    assert dl["reason"] is None

    # convert：直通 NSP 未转换 → skipped，无起止时间，不编造
    cv = by["convert"]
    assert cv["status"] == "skipped"
    assert cv["started_at"] is None and cv["finished_at"] is None
    assert cv["bytes"] is None

    # dispatch：派单 → 终态锚点齐全
    dp = by["dispatch"]
    assert dp["status"] == "ok"
    assert dp["started_at"] is not None and dp["finished_at"] is not None

    # install：开始无独立锚点（null + note），终态时间存在，重试 0、无原因
    ins = by["install"]
    assert ins["status"] == "ok"
    assert ins["started_at"] is None
    assert ins["finished_at"] is not None
    assert ins["retries"] == 0
    assert ins["reason"] is None
    assert ins["note"]

    # cleanup：当前平台按保留期统一清理，任务内不记录 → skipped + note
    cl = by["cleanup"]
    assert cl["status"] == "skipped"
    assert cl["started_at"] is None and cl["finished_at"] is None
    assert cl["note"]

    totals = body["totals"]
    assert totals["install_rc"] == 0
    assert totals["task_retries"] == 0
    assert totals["job_retries"] == 0
    assert totals["retries_total"] == 0
    assert totals["download_bytes"] == dl["bytes"]
    assert totals["convert_mode"] is None


def test_timeline_convert_failure_reason_and_job_retry_count(
    client: TestClient, settings: Settings, engine: Any
) -> None:
    _register(client, "switch-tl-cvfail")
    btih = "c" * 40
    resp = client.post(
        "/api/devices/switch-tl-cvfail/magnet",
        json={"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "Bad Pack", "title_id": "010081a00ee62801"},
        headers=_headers("POST", "/api/devices/switch-tl-cvfail/magnet"),
    )
    job_id = resp.json()["job"]["id"]

    save_dir = settings.data_root / "data" / btih
    save_dir.mkdir(parents=True, exist_ok=True)
    bad = save_dir / "bad.nsz"
    write_nsz(bad, b"X" * 128)
    raw = bad.read_bytes()
    bad.write_bytes(raw[:-24])  # 截断 zstd 流 → 解压失败
    engine.set_snapshot(btih, has_metadata=True, name="Bad Pack")
    engine.complete(btih, files=[])
    app = app_for(client)
    app.state.devices.sync_download_jobs()
    app.state.devices.sync_download_jobs()

    resp = _timeline(client, job_id)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    by = {s["stage"]: s for s in body["stages"]}

    cv = by["convert"]
    assert cv["status"] == "failed"
    assert cv["reason"] == "convert_failed"
    assert cv["note"] or cv["note"] is None
    # 转换失败未派发：dispatch/install 为 skipped，不编造安装时间
    assert by["dispatch"]["status"] == "skipped"
    assert by["install"]["status"] == "skipped"
    assert body["totals"]["install_rc"] is None
    assert body["totals"]["job_retries"] == 0

    # 既有重试端点（INSTALL 门禁 + 限流）；重试后 job 级重试次数记 1
    retry = client.post(
        f"/api/device-download-jobs/{job_id}/retry",
        headers=_headers("POST", f"/api/device-download-jobs/{job_id}/retry"),
    )
    assert retry.status_code == 200, retry.text

    resp = _timeline(client, job_id)
    body = resp.json()
    assert body["totals"]["job_retries"] == 1
    assert body["totals"]["retries_total"] == 1


def test_timeline_install_failure_reason_and_device_retries(
    client: TestClient, settings: Settings, engine: Any
) -> None:
    seeded = _seed_nsp_job(client, settings, engine, "switch-tl-iffail")
    job_id = seeded["job_id"]

    # 把已派发的安装任务回写为失败（rc=1、retries=2），模拟设备安装失败
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE device_tasks SET state = 'failed', result_code = 1, result_msg = 'install rc=1 packed',"
            " retries = 2 WHERE id = ?",
            (seeded["task_id"],),
        )
        conn.commit()
    finally:
        conn.close()

    resp = _timeline(client, job_id)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    by = {s["stage"]: s for s in body["stages"]}
    ins = by["install"]
    assert ins["status"] == "failed"
    assert ins["reason"] == "install_failed"
    assert ins["retries"] == 2
    assert "result_code=1" in ins["note"]
    assert body["totals"]["install_rc"] == 1
    assert body["totals"]["task_retries"] == 2
    assert body["totals"]["retries_total"] == 2


def test_timeline_historical_job_derived_without_fabrication(
    client: TestClient, settings: Settings, engine: Any
) -> None:
    # 历史任务：不落事件表，仅靠既有时间锚点派生；缺锚点必须 null + note，不得编造
    seeded = _seed_nsp_job(client, settings, engine, "switch-tl-hist")
    job_id = seeded["job_id"]

    conn = connect(settings.db_path)
    try:
        conn.execute("DELETE FROM device_job_stage_events WHERE job_id = ?", (job_id,))
        conn.commit()
    finally:
        conn.close()

    resp = _timeline(client, job_id)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    by = {s["stage"]: s for s in body["stages"]}

    dl = by["download"]
    assert dl["derived"] is True
    assert dl["started_at"] is not None  # 来自 job created_at（真实锚点）
    dp = by["dispatch"]
    assert dp["derived"] is True
    assert dp["started_at"] is not None and dp["finished_at"] is not None
    ins = by["install"]
    assert ins["started_at"] is None  # 无独立锚点 → null，不编造
    assert ins["finished_at"] is not None


def test_timeline_permissions_readonly_anonymous_and_cross_device(
    client: TestClient, settings: Settings, engine: Any
) -> None:
    seeded = _seed_nsp_job(client, settings, engine, "switch-tl-acl")
    job_id = seeded["job_id"]

    # 匿名未登录 → 401（非公开读）
    anon = client.get(f"/api/device-download-jobs/{job_id}/timeline")
    assert anon.status_code == 401, anon.text

    # 未配置 ACL 的只读账号 → 现状口径可读（200）
    guest = _timeline(client, job_id, _GUEST)
    assert guest.status_code == 200, guest.text

    # 管理员 → 200
    admin = _timeline(client, job_id, _ADMIN)
    assert admin.status_code == 200, admin.text

    # 未配置 ACL 的只读账号：可见设备但不可写，重试端点 INSTALL 缺权 → 403
    retry_ro = client.post(
        f"/api/device-download-jobs/{job_id}/retry",
        headers=_headers("POST", f"/api/device-download-jobs/{job_id}/retry", _GUEST),
    )
    assert retry_ro.status_code == 403, retry_ro.text

    # ACL 配置后：guest 仅被授权另一台设备，跨设备读时间线 → 404（防 IDOR）
    other = "switch-tl-other"
    _register(client, other)
    grant_path = f"/api/devices/{other}/acl"
    granted = client.put(
        grant_path,
        json={"actor_kind": "email", "actor_key": _GUEST, "permissions": ["view"]},
        headers=_headers("PUT", grant_path),
    )
    assert granted.status_code == 200, granted.text

    denied = _timeline(client, job_id, _GUEST)
    assert denied.status_code == 404, denied.text

    # 只读账号不可调用既有重试写接口：设备不可见 → 404（既有 IDOR 门禁口径），
    # 时间线只读接口不绕过写门禁；重试仍走既有 INSTALL + 限流端点。
    retry = client.post(
        f"/api/device-download-jobs/{job_id}/retry",
        headers=_headers("POST", f"/api/device-download-jobs/{job_id}/retry", _GUEST),
    )
    assert retry.status_code == 404, retry.text
