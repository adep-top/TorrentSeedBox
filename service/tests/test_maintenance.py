"""F3 定时维护与存储巡检单测（docs/17 §F F3；G2 调度补强 docs/17 §G G2）。

覆盖：
- 设置默认值保守 / 旧配置兼容 / 范围与阈值校验；
- dry-run 只读预演不删文件；执行模式二次确认门禁（缺确认 400）；
- 白名单 / 终态 / 过期 / 路径越界 / 符号链接 / 非白名单拒绝；不删种子源与用户数据；
- 存储阈值判定、离线巡检冷却与去重；权限门控；状态接口边界；
- G2：`run_scheduled` 后台 tick 三开关门控、定时清理强制 dry-run、可控时钟下的
  保留期到期 / 冷却去重 / reminder / resolve 状态机与 last_run、inspect.state 落库。
"""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import maintenance as maintenance_mod
from app.config import Settings
from app.db import connect, initialize_database, read_setting, write_settings
from app.errors import ApiError
from app.main import create_app
from app.maintenance import MaintenanceService
from tests.conftest import TEST_SECRET, app_for, sign_headers

NOW = int(time.time())
OLD = NOW - 30 * 86400


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_root=tmp_path / "data",
        gateway_secret=TEST_SECRET,
        public_base_url="https://box.adep.top",
    )


def _seed_device(
    conn: sqlite3.Connection,
    device_id: str = "switch-01",
    status: str = "online",
    last_seen: int = NOW,
) -> None:
    conn.execute(
        "INSERT INTO devices (device_id, token_hash, token_hint, name, source, created_at,"
        " last_seen_at, status) VALUES (?, ?, ?, '', 'self', ?, ?, ?)",
        (device_id, "hash", "hint", NOW, last_seen, status),
    )


def _seed_job(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    device_id: str = "switch-01",
    state: str = "done",
) -> None:
    conn.execute(
        "INSERT INTO device_download_jobs (id, device_id, torrent_task_id, title, file_name,"
        " source_format, converted_format, convert_state, convert_error, convert_mode, state,"
        " error, convert_bytes, convert_progress, created_at, updated_at, convert_started_at)"
        " VALUES (?, ?, 1, 't', 'f.nsp', 'nsp', 'nsp', 'done', '', 'after_download', ?, '',"
        " 0, 0, ?, ?, NULL)",
        (job_id, device_id, state, NOW, NOW),
    )


def _seed_snapshot(
    conn: sqlite3.Connection,
    device_id: str,
    free: int | None,
    total: int | None,
    mounted: int = 1,
    captured_at: int = NOW,
) -> None:
    conn.execute(
        "INSERT INTO device_storage_snapshots (device_id, captured_at, sd_free, sd_total,"
        " sd_mounted, source) VALUES (?, ?, ?, ?, ?, 'heartbeat')",
        (device_id, captured_at, free, total, mounted),
    )


def _touch(path: Path, *, old: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"payload" * 1024)
    if old:
        os.utime(path, (OLD, OLD))
    return path


def _set(settings: Settings, mapping: dict[str, Any]) -> None:
    conn = connect(settings.db_path)
    try:
        write_settings(conn, mapping)
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return _make_settings(tmp_path)


@pytest.fixture()
def client(settings: Settings) -> Iterator[TestClient]:
    initialize_database(settings)
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture()
def service(settings: Settings) -> MaintenanceService:
    initialize_database(settings)
    from app.notifications import NotificationService

    return MaintenanceService(settings, notifier=NotificationService(settings))


# —— 设置默认值 / 兼容 / 校验 ——


def test_maintenance_defaults_are_conservative(client: TestClient) -> None:
    resp = client.get("/api/settings", headers=sign_headers(method="GET", path="/api/settings"))
    assert resp.status_code == 200
    s = resp.json()["settings"]
    # 新增维护项默认关闭 / 保守 / dry-run 优先
    assert s["maintenance.cleanup_enabled"] is False
    assert s["maintenance.dry_run"] is True
    assert s["maintenance.retention_days"] == 14
    assert s["maintenance.cleanup_scopes"] == ["convert_products"]
    assert s["maintenance.storage_enabled"] is False
    assert s["maintenance.storage_free_mb"] == 2048
    assert s["maintenance.storage_free_pct"] == 10
    assert s["maintenance.offline_enabled"] is False
    assert s["maintenance.offline_after_sec"] == 90
    assert s["maintenance.alert_cooldown_minutes"] == 30
    # 既有 automation 三项默认值与语义不变（硬约束）
    assert s["automation.on_install_done_action"] == "none"
    assert s["automation.retry_failed"] is False
    assert s["automation.timeout_cleanup_sec"] == 1800


def test_maintenance_old_config_compat(client: TestClient) -> None:
    # 旧版本已落库的未知键不被清掉；PUT 只更新本次传入的键。
    app = app_for(client)
    conn = connect(app.state.settings.db_path)
    write_settings(conn, {"legacy.unknown_key": "keep-me"})
    conn.commit()
    conn.close()
    resp = client.put(
        "/api/settings",
        json={"maintenance.retention_days": 7},
        headers=sign_headers(method="PUT", path="/api/settings"),
    )
    assert resp.status_code == 200
    conn = connect(app.state.settings.db_path)
    row = conn.execute("SELECT value FROM settings WHERE key = 'legacy.unknown_key'").fetchone()
    conn.close()
    assert row is not None
    import json as _json
    assert _json.loads(row["value"]) == "keep-me"


def test_maintenance_settings_validation(client: TestClient) -> None:
    def put(body: dict[str, Any]):
        return client.put(
            "/api/settings", json=body, headers=sign_headers(method="PUT", path="/api/settings")
        )
    assert put({"maintenance.cleanup_scopes": ["not_a_scope"]}).status_code == 400
    assert put({"maintenance.storage_free_pct": 101}).status_code == 400
    assert put({"maintenance.retention_days": 0}).status_code == 400
    assert put({"maintenance.offline_after_sec": 10}).status_code == 400
    assert put({"maintenance.alert_cooldown_minutes": 0}).status_code == 400
    assert put({"maintenance.storage_free_mb": 1024}).status_code == 200
    resp = put({"maintenance.cleanup_scopes": ["cache_temp"]})
    assert resp.status_code == 200
    s = client.get("/api/settings", headers=sign_headers(method="GET", path="/api/settings")).json()["settings"]
    assert s["maintenance.cleanup_scopes"] == ["cache_temp"]


# —— 扫描夹具：终态过期 / 在途 / 无记录 / 新建 / 种子源 / 缓存残留 / 符号链接 ——


def _lay_out(settings: Settings) -> dict[str, Path]:
    root = settings.data_root
    paths = {
        "eligible": _touch(root / "data/convert/0000000001/old.nsp", old=True),
        "fresh": _touch(root / "data/convert/0000000001/new.nsp"),
        "active": _touch(root / "data/convert/0000000002/active.nsp", old=True),
        "missing": _touch(root / "data/convert/0000000099/missing.nsp", old=True),
        # 种子源数据：白名单外，绝不扫描/删除
        "source": _touch(root / "data/abcd1234/source.nsz", old=True),
        "cache_temp": _touch(root / "cache/.tmp-source-old.json", old=True),
        "cache_final": _touch(root / "cache/sources/actual.json", old=True),
    }
    link = root / "data/convert/0000000001/link.nsp"
    link.symlink_to(paths["source"])
    paths["symlink"] = link
    return paths


def _seed_jobs(settings: Settings) -> None:
    conn = connect(settings.db_path)
    _seed_device(conn)
    _seed_job(conn, job_id=1, state="done")
    _seed_job(conn, job_id=2, state="downloading")
    conn.commit()
    conn.close()


def test_preview_dry_run_does_not_delete(service: MaintenanceService, settings: Settings) -> None:
    _seed_jobs(settings)
    paths = _lay_out(settings)
    report = service.scan(dry_run=True)
    reasons = {i["rel_path"]: i["reason"] for i in report["items"]}
    statuses = {i["rel_path"]: i["status"] for i in report["items"]}

    assert statuses["data/convert/0000000001/old.nsp"] == "eligible"
    assert reasons["data/convert/0000000001/new.nsp"] == "within_retention"
    assert reasons["data/convert/0000000002/active.nsp"] == "job_in_progress"
    assert reasons["data/convert/0000000099/missing.nsp"] == "job_record_missing"
    assert reasons["data/convert/0000000001/link.nsp"] == "symlink"
    # 种子源不在扫描清单内
    assert "data/abcd1234/source.nsz" not in statuses
    # dry-run：所有文件仍在
    for path in paths.values():
        assert path.exists(), path

    summary = report["summary"]
    assert summary["eligible"] == 1
    assert summary["skipped"] >= 4


def test_execute_requires_confirmed(service: MaintenanceService, settings: Settings) -> None:
    _seed_jobs(settings)
    paths = _lay_out(settings)
    with pytest.raises(ApiError) as exc:
        service.run_cleanup(dry_run=False, confirmed=False)
    assert exc.value.status == 400
    assert exc.value.code == "TSB_CONFIRM_REQUIRED"
    # 未确认：文件原样保留
    for path in paths.values():
        assert path.exists()


def test_execute_deletes_only_eligible_whitelisted(
    service: MaintenanceService, settings: Settings
) -> None:
    _seed_jobs(settings)
    paths = _lay_out(settings)
    service.run_cleanup(dry_run=False, confirmed=True, actor="admin-test")

    assert not paths["eligible"].exists()
    # 在途 / 新建 / 无记录 / 符号链接 / 种子源 / 缓存文件均保留
    for key in ("fresh", "active", "missing", "symlink", "source", "cache_temp", "cache_final"):
        assert paths[key].exists(), key

    last_run = service.last_run()
    assert last_run is not None
    assert last_run["mode"] == "execute"
    assert last_run["summary"]["deleted"] == 1
    assert last_run["summary"]["bytes_freed"] > 0


def test_delete_rejects_out_of_root_and_non_whitelist(service: MaintenanceService) -> None:
    """删除前二次复核：绝对路径越界、非白名单前缀一律拒绝，不动磁盘。"""
    outside = Path("/tmp/tsb-maintenance-outside-guard.txt")
    outside.write_text("keep")
    try:
        result = service._delete_eligible(
            [
                {"rel_path": "/tmp/tsb-maintenance-outside-guard.txt", "status": "eligible",
                 "scope": "convert_products", "size_bytes": 0},
                {"rel_path": "state/transfers/leak.nsp", "status": "eligible",
                 "scope": "convert_products", "size_bytes": 0},
            ]
        )
        assert result == {"deleted": 0, "bytes_freed": 0}
        assert outside.exists()
    finally:
        outside.unlink(missing_ok=True)


def test_cache_temp_scope_only_matches_temp_files(service: MaintenanceService, settings: Settings) -> None:
    conn = connect(settings.db_path)
    write_settings(conn, {"maintenance.cleanup_scopes": ["cache_temp"]})
    conn.commit()
    conn.close()
    paths = _lay_out(settings)
    report = service.scan(dry_run=True)
    reasons = {i["rel_path"]: i["reason"] for i in report["items"]}
    assert reasons["cache/.tmp-source-old.json"] == "eligible"
    assert reasons["cache/sources/actual.json"] == "not_temp_file"
    # 转换目录不在 cache_temp 范围
    assert not any("data/convert" in rel for rel in reasons)
    for path in paths.values():
        assert path.exists()


# —— 存储阈值 / 离线巡检 ——


def _notify_rows(conn: sqlite3.Connection, key: str) -> list[Any]:
    return conn.execute(
        "SELECT * FROM device_events WHERE dedup_key = ? ORDER BY id", (key,)
    ).fetchall()


def test_storage_threshold_eval(service: MaintenanceService, settings: Settings) -> None:
    conn = connect(settings.db_path)
    _seed_device(conn, "sw-1")
    _seed_snapshot(conn, "sw-1", free=100 * 1024**2, total=64 * 1024**3)  # 100 MiB
    conn.commit()
    conn.close()

    _set(settings, {
        "maintenance.storage_enabled": True,
        "maintenance.storage_free_mb": 2048,
        "maintenance.storage_free_pct": 10,
    })

    result = service.evaluate_inspection()
    active = result["active"]
    assert any(v["type"] == "maintenance_storage_low" for v in active.values())

    # 空间充足 → 不再报低水位
    conn = connect(settings.db_path)
    conn.execute("UPDATE device_storage_snapshots SET sd_free = ? WHERE device_id = 'sw-1'", (60 * 1024**3,))
    conn.commit()
    conn.close()
    result = service.evaluate_inspection()
    assert not any(v["type"] == "maintenance_storage_low" for v in result["active"].values())


def test_offline_eval_cooldown_and_dedup(service: MaintenanceService, settings: Settings) -> None:
    conn = connect(settings.db_path)
    _seed_device(conn, "sw-2", status="offline", last_seen=NOW - 600)
    conn.commit()
    conn.close()
    _set(settings, {
        "maintenance.offline_enabled": True,
        "maintenance.offline_after_sec": 90,
        "maintenance.alert_cooldown_minutes": 30,
    })

    first = service.evaluate_inspection()
    assert first["active_count"] == 1
    key = next(iter(first["active"]))

    second = service.evaluate_inspection()
    assert second["active_count"] == 1
    conn = connect(settings.db_path)
    rows = _notify_rows(conn, key)
    conn.close()
    # 冷却窗口内不重复外发：仅一条 sent/unconfigured 事件行
    assert len(rows) == 1

    # 推进冷却窗口后允许提醒（状态层记录 last_sent 过期）
    conn = connect(settings.db_path)
    conn.execute("UPDATE settings SET value = ? WHERE key = 'maintenance.inspect.state'", ("{}",))
    conn.commit()
    conn.close()


def test_inspection_status_endpoint_boundary(client: TestClient) -> None:
    resp = client.get("/api/maintenance/status", headers=sign_headers(method="GET", path="/api/maintenance/status"))
    assert resp.status_code == 200
    body = resp.json()
    assert "config" in body
    assert "last_cleanup" in body
    assert "inspection" in body
    assert body["inspection"]["devices"] == []


# —— 权限门控 ——


def test_maintenance_permission_gate(client: TestClient) -> None:
    readonly_get = sign_headers(method="GET", path="/api/maintenance/status", email="readonly@example.com")
    assert client.get("/api/maintenance/status", headers=readonly_get).status_code == 200
    for path in (
        "/api/maintenance/cleanup/preview",
        "/api/maintenance/cleanup/run",
        "/api/maintenance/inspect/check",
    ):
        readonly = sign_headers(method="POST", path=path, email="readonly@example.com")
        assert client.post(path, headers=readonly).status_code == 403, path

    admin = sign_headers(method="POST", path="/api/maintenance/cleanup/preview")
    resp = client.post("/api/maintenance/cleanup/preview", headers=admin)
    assert resp.status_code == 200
    assert resp.json()["mode"] == "dry_run"

def test_cleanup_run_audit_detail_reports_actual_deletion(
    client: TestClient, settings: Settings
) -> None:
    """执行模式审计摘要必须记录实际删除数量/字节数（不能只读预演 summary）。"""
    _seed_jobs(settings)
    paths = _lay_out(settings)
    size = paths["eligible"].stat().st_size
    headers = sign_headers(method="POST", path="/api/maintenance/cleanup/run")
    resp = client.post(
        "/api/maintenance/cleanup/run",
        json={"dry_run": False, "confirmed": True},
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["deletion"]["deleted"] == 1
    assert body["deletion"]["bytes_freed"] == size
    assert not paths["eligible"].exists()
    conn = connect(settings.db_path)
    row = conn.execute(
        "SELECT detail FROM audit_logs WHERE action = 'maintenance.cleanup_run'"
        " AND detail LIKE '模式 %' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    assert row is not None
    assert "删除 1 项" in row["detail"]
    assert "候选 1 项" in row["detail"]


# —— G2：后台 tick（run_scheduled）三开关门控 ——


def test_run_scheduled_skips_everything_when_disabled(
    service: MaintenanceService, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """三开关默认关闭：tick 既不跑清理也不跑巡检。"""
    cleanup_calls: list[dict[str, Any]] = []
    inspect_calls: list[int] = []

    def _run_cleanup(**kw: Any) -> dict[str, Any]:
        cleanup_calls.append(kw)
        return {"mode": "dry_run"}

    def _evaluate_inspection() -> dict[str, Any]:
        inspect_calls.append(1)
        return {}

    monkeypatch.setattr(service, "run_cleanup", _run_cleanup)
    monkeypatch.setattr(service, "evaluate_inspection", _evaluate_inspection)

    result = service.run_scheduled()

    assert cleanup_calls == []
    assert inspect_calls == []
    assert result == {"cleanup": None, "inspection": None}


def test_run_scheduled_runs_cleanup_dry_run_when_enabled(
    service: MaintenanceService, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """cleanup_enabled 开启：tick 进入清理，且定时口径强制 dry-run、actor=scheduled。"""
    _set(settings, {"maintenance.cleanup_enabled": True})
    seen: dict[str, Any] = {}
    monkeypatch.setattr(
        service, "run_cleanup", lambda **kw: seen.update(kw) or {"mode": "dry_run", "dry_run": True}
    )
    monkeypatch.setattr(service, "evaluate_inspection", lambda: None)

    result = service.run_scheduled()

    assert seen == {"dry_run": True, "actor": "scheduled"}
    assert result["cleanup"] is not None


def test_run_scheduled_inspection_gated_by_switches(
    service: MaintenanceService, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """存储/离线任一开启才调用 evaluate_inspection；双关跳过。"""
    inspect_calls: list[int] = []
    monkeypatch.setattr(service, "run_cleanup", lambda **kw: None)

    def _evaluate_inspection() -> dict[str, Any]:
        inspect_calls.append(1)
        return {}

    monkeypatch.setattr(service, "evaluate_inspection", _evaluate_inspection)

    _set(settings, {"maintenance.storage_enabled": True})
    service.run_scheduled()
    assert inspect_calls == [1]

    _set(settings, {"maintenance.storage_enabled": False, "maintenance.offline_enabled": True})
    service.run_scheduled()
    assert len(inspect_calls) == 2

    _set(settings, {"maintenance.offline_enabled": False})
    service.run_scheduled()
    assert len(inspect_calls) == 2


def test_scheduled_cleanup_never_deletes_even_in_execute_config(
    service: MaintenanceService, settings: Settings
) -> None:
    """后台 tick 不持有二次确认：即使配置 dry_run=false，定时清理仍强制 dry-run 不删除。"""
    _seed_jobs(settings)
    paths = _lay_out(settings)
    _set(settings, {"maintenance.cleanup_enabled": True, "maintenance.dry_run": False})

    result = service.run_scheduled()

    assert paths["eligible"].exists(), "定时 tick 不得删除候选文件"
    assert result["cleanup"]["mode"] == "dry_run"
    assert result["cleanup"]["deletion"] == {"deleted": 0, "bytes_freed": 0}
    last_run = service.last_run()
    assert last_run is not None
    assert last_run["actor"] == "scheduled"
    assert last_run["mode"] == "dry_run"
    assert last_run["dry_run"] is True


# —— G2：可控时钟下的保留期 / 冷却 / 状态机 ——


def test_retention_clock_advance_makes_fresh_file_eligible(
    service: MaintenanceService, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """注入可控时钟：未过保留期跳过；时钟推进越过保留期后转为候选。"""
    _seed_jobs(settings)
    paths = _lay_out(settings)
    clock = {"v": NOW}
    monkeypatch.setattr(maintenance_mod, "_now", lambda: clock["v"])

    report = service.run_cleanup(actor="test")
    reasons = {i["rel_path"]: i["reason"] for i in report["items"]}
    assert reasons["data/convert/0000000001/new.nsp"] == "within_retention"

    clock["v"] = NOW + 20 * 86400  # 越过默认 14 天保留期
    report = service.run_cleanup(actor="test")
    reasons = {i["rel_path"]: i["reason"] for i in report["items"]}
    assert reasons["data/convert/0000000001/new.nsp"] == "eligible"
    # 未到期文件仍在磁盘（dry-run 未删）
    assert paths["fresh"].exists()


def test_offline_inspection_trigger_cooldown_reminder_resolve(
    service: MaintenanceService, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """离线巡检：首次触发一次；冷却内不重复；冷却后 reminder；设备恢复后 resolve 落库。"""
    conn = connect(settings.db_path)
    _seed_device(conn, "sw-9", status="offline", last_seen=NOW - 600)
    conn.commit()
    conn.close()
    _set(
        settings,
        {
            "maintenance.offline_enabled": True,
            "maintenance.offline_after_sec": 90,
            "maintenance.alert_cooldown_minutes": 30,
        },
    )
    clock = {"v": NOW}
    monkeypatch.setattr(maintenance_mod, "_now", lambda: clock["v"])

    first = service.evaluate_inspection()
    assert first["active_count"] == 1
    key = next(iter(first["active"]))
    conn = connect(settings.db_path)
    assert len(_notify_rows(conn, key)) == 1
    conn.close()

    # 冷却窗口内：不重复外发，活跃告警仍在
    second = service.evaluate_inspection()
    assert second["active_count"] == 1
    conn = connect(settings.db_path)
    assert len(_notify_rows(conn, key)) == 1
    conn.close()

    # 越过冷却窗口 → reminder 允许再发一条
    clock["v"] += 31 * 60
    third = service.evaluate_inspection()
    assert third["active_count"] == 1
    conn = connect(settings.db_path)
    assert len(_notify_rows(conn, key)) == 2
    conn.close()

    # 巡检状态落库：active/sent/last_check
    state = read_setting(connect(settings.db_path), maintenance_mod._INSPECT_STATE_KEY)
    assert state is not None
    assert state["last_check"] == clock["v"]
    assert state["active"][key]["type"] == "maintenance_offline"
    assert state["sent"][key] == clock["v"]

    # 设备恢复在线 → issue 解除，active 清空，sent 标记清除
    conn = connect(settings.db_path)
    conn.execute(
        "UPDATE devices SET status = 'online', last_seen_at = ? WHERE device_id = 'sw-9'",
        (clock["v"],),
    )
    conn.commit()
    conn.close()
    fourth = service.evaluate_inspection()
    assert fourth["active_count"] == 0
    state = read_setting(connect(settings.db_path), maintenance_mod._INSPECT_STATE_KEY)
    assert state is not None
    assert key not in state["active"]
    assert key not in state["sent"]


def test_storage_inspection_disabled_then_low_watermark_triggers(
    service: MaintenanceService, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """存储巡检关闭时低水位也不产生 issue；开启后触发且冷却内不重复。"""
    conn = connect(settings.db_path)
    _seed_device(conn, "sw-10")
    _seed_snapshot(conn, "sw-10", free=100 * 1024**2, total=64 * 1024**3)
    conn.commit()
    conn.close()

    # 关闭：即使低水位也无 issue
    result = service.evaluate_inspection()
    assert result["active_count"] == 0

    _set(
        settings,
        {
            "maintenance.storage_enabled": True,
            "maintenance.storage_free_mb": 2048,
            "maintenance.storage_free_pct": 10,
        },
    )
    first = service.evaluate_inspection()
    assert any(v["type"] == "maintenance_storage_low" for v in first["active"].values())
    key = next(k for k, v in first["active"].items() if v["type"] == "maintenance_storage_low")

    second = service.evaluate_inspection()
    assert second["active_count"] == 1
    conn = connect(settings.db_path)
    assert len(_notify_rows(conn, key)) == 1
    conn.close()


# —— G2：常驻接线固化 ——


def test_device_jobs_loop_references_maintenance_scheduled() -> None:
    """`_device_jobs_loop` 每轮确实调用 maintenance.run_scheduled（后台常驻接线）。"""
    import inspect as _inspect

    from app import main as main_mod

    source = _inspect.getsource(main_mod._device_jobs_loop)
    assert "maintenance.run_scheduled" in source
