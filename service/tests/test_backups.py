"""§S S1 SQLite 在线备份单测（docs/17 §S）。

覆盖：
- 默认值保守（关闭 / 间隔 1440 / 保留 7 天 / 目录空 / 冷却 30）；
- 备份文件生成、可被 sqlite3 打开、integrity_check=ok、迁移数可读；
- 双重轮转：过期匹配文件删除、数量上限兜底、非备份命名文件保留；
- 默认关闭时 tick 不产生备份；到点门控；
- 手动 run 接口：管理员 200 + 审计 `backup.run`（actor/role/target）；缺 `confirmed` 400；
  只读 403 / 匿名 401；verify 路径穿越拒绝、不存在 404；
- 校验失败路径：不更新「最近成功」、告警走去重键 `db_backup:fail`、旧备份完好、无临时文件残留。

全部用 tmp_path 隔离夹具 + FakeTorrentEngine 口径，不连真机、不读生产库。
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

from app.backups import BackupService
from app.config import Settings
from app.db import connect, initialize_database, write_settings
from app.errors import ApiError
from app.main import create_app
from app.notifications import NotificationService
from tests.conftest import TEST_SECRET, sign_headers

NOW = int(time.time())
OLD = NOW - 30 * 86400
EXPECTED_MIGRATIONS = 36


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_root=tmp_path / "data",
        gateway_secret=TEST_SECRET,
        public_base_url="https://box.adep.top",
    )


def _set(settings: Settings, mapping: dict[str, Any]) -> None:
    conn = connect(settings.db_path)
    try:
        write_settings(conn, mapping)
    finally:
        conn.close()


class _SpyNotifier:
    """记录 notify 调用，不真正外发。"""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def notify(self, **kwargs: Any) -> dict[str, Any]:
        self.events.append(kwargs)
        return {"id": None, "delivery": "unconfigured"}


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return _make_settings(tmp_path)


@pytest.fixture()
def client(settings: Settings) -> Iterator[TestClient]:
    initialize_database(settings)
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture()
def service(settings: Settings) -> BackupService:
    initialize_database(settings)
    return BackupService(settings, notifier=NotificationService(settings))


# —— 默认值 / 设置校验 ——


def test_backup_defaults_are_conservative(client: TestClient) -> None:
    resp = client.get("/api/settings", headers=sign_headers(method="GET", path="/api/settings"))
    assert resp.status_code == 200
    s = resp.json()["settings"]
    assert s["backup.enabled"] is False
    assert s["backup.interval_minutes"] == 1440
    assert s["backup.keep_days"] == 7
    assert s["backup.dir"] == ""
    assert s["backup.alert_cooldown_minutes"] == 30
    # 既有 production 默认值未被本轮改动
    assert s["automation.on_install_done_action"] == "none"
    assert s["automation.retry_failed"] is False
    assert s["maintenance.cleanup_enabled"] is False
    assert s["maintenance.dry_run"] is True
    assert s["media.auto_sync_enabled"] is False


def test_backup_settings_validation(client: TestClient) -> None:
    def put(body: dict[str, Any]):
        return client.put(
            "/api/settings", json=body, headers=sign_headers(method="PUT", path="/api/settings")
        )

    assert put({"backup.interval_minutes": 0}).status_code == 400
    assert put({"backup.keep_days": 0}).status_code == 400
    assert put({"backup.alert_cooldown_minutes": 0}).status_code == 400
    assert put({"backup.interval_minutes": 10080}).status_code == 200
    assert put({"backup.dir": "/var/lib/tsb-backups"}).status_code == 200


# —— 备份生成 / 校验 / 状态 ——


def test_run_backup_creates_valid_file(service: BackupService, settings: Settings) -> None:
    result = service.run_backup(trigger="manual", actor="tester")
    assert result["ok"] is True
    name = result["file"]
    assert name.startswith("app-") and name.endswith(".db")
    backup_dir = settings.db_path.parent / "backups"
    final_path = backup_dir / name
    assert final_path.is_file()

    # 备份可被独立打开：integrity ok、迁移数可读。
    conn = sqlite3.connect(str(final_path))
    try:
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        migrations = int(conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0])
    finally:
        conn.close()
    assert integrity == "ok"
    assert migrations == EXPECTED_MIGRATIONS

    status = service.status()
    assert status["last_file"] == name
    assert status["last_integrity"] == "ok"
    assert status["last_migrations"] == EXPECTED_MIGRATIONS
    assert status["retained_count"] == 1
    assert status["retained_bytes"] > 0
    assert status["running"] is False


def test_scheduled_disabled_by_default(service: BackupService, settings: Settings) -> None:
    calls: list[dict[str, Any]] = []

    def _run_backup(**kw: Any) -> dict[str, Any]:
        calls.append(kw)
        return {"ok": True}

    service.run_backup = _run_backup  # type: ignore[method-assign]
    result = service.run_scheduled()
    assert result == {"skipped": "disabled"}
    assert calls == []
    assert not (settings.db_path.parent / "backups").exists() or not list(
        (settings.db_path.parent / "backups").glob("*.db")
    )


def test_scheduled_not_due_within_interval(service: BackupService, settings: Settings) -> None:
    _set(settings, {"backup.enabled": True, "backup.interval_minutes": 1440})
    first = service.run_backup(trigger="scheduled", actor="scheduled")
    assert first["ok"] is True
    again = service.run_scheduled()
    assert again["skipped"] == "not_due"
    status = service.status()
    assert status["retained_count"] == 1


# —— 轮转：过期删除 / 数量上限 / 非备份文件保留 ——


def _lay_out_backup_dir(settings: Settings, items: list[tuple[str, bool, bytes]]) -> Path:
    directory = settings.db_path.parent / "backups"
    directory.mkdir(parents=True, exist_ok=True)
    for name, old, payload in items:
        path = directory / name
        path.write_bytes(payload)
        if old:
            os.utime(path, (OLD, OLD))
    return directory


def test_rotation_deletes_expired_matching_keeps_others(service: BackupService, settings: Settings) -> None:
    directory = _lay_out_backup_dir(
        settings,
        [
            ("app-20200101-000000Z.db", True, b"old-backup"),
            ("app-20200102-000000Z.db", True, b"old-backup-2"),
            ("notes.txt", True, b"not-a-backup-keep-me"),
            ("config.toml", False, b"[keep]"),
        ],
    )
    result = service.run_backup(trigger="manual", actor="tester")
    assert result["ok"] is True

    remaining = {p.name for p in directory.iterdir()}
    assert "app-20200101-000000Z.db" not in remaining
    assert "app-20200102-000000Z.db" not in remaining
    assert "notes.txt" in remaining
    assert "config.toml" in remaining
    assert (directory / result["file"]).is_file()


def test_rotation_capacity_keeps_at_least_min_count(service: BackupService, settings: Settings) -> None:
    # 20 份近 mtime 匹配文件；keep_days=7 → 数量上限 max(14, 14)=14，最旧 6 份被容量淘汰。
    items: list[tuple[str, bool, bytes]] = []
    for idx in range(20):
        stamp = f"202601{idx + 1:02d}-000000Z"
        items.append((f"app-{stamp}.db", False, b"x" * 1024))
    directory = _lay_out_backup_dir(settings, items)
    _set(settings, {"backup.keep_days": 7})
    cfg = service.get_config()
    service._rotate(cfg, NOW)
    remaining = [p.name for p in directory.iterdir() if p.name.endswith(".db")]
    assert len(remaining) == 14


# —— 接口门禁 / 审计 ——


def test_manual_run_endpoint_admin_audit(client: TestClient, settings: Settings) -> None:
    resp = client.post(
        "/api/backups/run", json={"confirmed": True}, headers=sign_headers(method="POST", path="/api/backups/run")
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["migrations"] == EXPECTED_MIGRATIONS

    logs = client.get("/api/audit-logs", headers=sign_headers(method="GET", path="/api/audit-logs")).json()["items"]
    rows = [row for row in logs if row["action"] == "backup.run"]
    assert rows, "手动备份未落审计"
    row = next((r for r in rows if r["target"] == body["file"]), None)
    assert row is not None, "审计行未记录备份文件名"
    assert row["actor_email"] == "adep@foxmail.com"
    assert row["actor_role"] == "admin"


def test_run_requires_confirmed(client: TestClient) -> None:
    resp = client.post(
        "/api/backups/run", json={}, headers=sign_headers(method="POST", path="/api/backups/run")
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"


def test_status_and_run_permission_gate(client: TestClient) -> None:
    anon = client.get("/api/backups/status")
    assert anon.status_code == 401
    assert anon.json()["error"]["code"].startswith("TSB_AUTH_")

    readonly = client.get(
        "/api/backups/status", headers=sign_headers(method="GET", path="/api/backups/status", email="guest@example.test")
    )
    assert readonly.status_code == 403
    assert readonly.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"

    anon_run = client.post("/api/backups/run", json={"confirmed": True})
    assert anon_run.status_code == 401

    readonly_run = client.post(
        "/api/backups/run",
        json={"confirmed": True},
        headers=sign_headers(method="POST", path="/api/backups/run", email="guest@example.test"),
    )
    assert readonly_run.status_code == 403

    anon_verify = client.post("/api/backups/app-x.db/verify", json={})
    assert anon_verify.status_code == 401

    readonly_verify = client.post(
        "/api/backups/app-x.db/verify",
        json={},
        headers=sign_headers(method="POST", path="/api/backups/app-x.db/verify", email="guest@example.test"),
    )
    assert readonly_verify.status_code == 403


def test_verify_rejects_traversal_and_missing(service: BackupService) -> None:
    with pytest.raises(ApiError) as exc:
        service.verify("../etc/passwd")
    assert exc.value.status == 400

    with pytest.raises(ApiError) as exc:
        service.verify("app-20200101-000000Z.db")
    assert exc.value.status == 404
    assert exc.value.code == "TSB_BACKUP_NOT_FOUND"


def test_verify_ok_on_real_backup(service: BackupService) -> None:
    first = service.run_backup(trigger="manual", actor="tester")
    verified = service.verify(first["file"])
    assert verified["ok"] is True
    assert verified["integrity"] == "ok"
    assert verified["migrations"] == EXPECTED_MIGRATIONS


# —— 校验失败路径 ——


def test_failure_path_keeps_last_success_and_alerts_with_dedup_key(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    initialize_database(settings)
    spy = _SpyNotifier()
    svc = BackupService(settings, notifier=spy)
    good = svc.run_backup(trigger="manual", actor="tester")
    assert good["ok"] is True
    good_file = good["file"]
    good_state = svc._read_state()
    backup_dir = settings.db_path.parent / "backups"

    # 模拟备份文件完整性校验返回非 ok。
    def _bad_inspect(_path: Path) -> dict[str, Any]:
        return {"integrity": "corrupt-page", "migrations": 0, "user_version": 0}

    monkeypatch.setattr(svc, "_inspect_backup", _bad_inspect)

    failed = svc.run_backup(trigger="manual", actor="tester")
    assert failed["ok"] is False

    # 最近成功记录未被失败轮覆盖；旧备份完好；无 .tmp 残留。
    state = svc._read_state()
    assert state["last_success_at"] == good_state["last_success_at"]
    assert state["last_file"] == good_file
    assert (backup_dir / good_file).is_file()
    assert not list(backup_dir.glob("*.tmp"))

    # 告警走去重键 db_backup:fail。
    assert spy.events, "失败未触发通知"
    assert spy.events[0]["dedup_key"] == "db_backup:fail"
    assert spy.events[0]["level"] == "critical"


def test_failure_cooldown_suppresses_repeat_alert(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    initialize_database(settings)
    spy = _SpyNotifier()
    svc = BackupService(settings, notifier=spy)
    monkeypatch.setattr(
        svc, "_inspect_backup", lambda _p: {"integrity": "corrupt", "migrations": 0, "user_version": 0}
    )
    first = svc.run_backup(trigger="manual", actor="tester")
    second = svc.run_backup(trigger="manual", actor="tester")
    assert first["ok"] is False
    assert second["ok"] is False
    assert len(spy.events) == 1, "冷却窗口内重复失败不应再次告警"


# —— T3 健康面板备份汇总（health_summary，只读、不写 settings、不触发备份） ——


def _write_state(settings: Settings, state: dict[str, Any] | None) -> None:
    _set(settings, {"backup.state": state})


def test_health_summary_disabled_when_off(service: BackupService) -> None:
    summary = service.health_summary()
    assert summary["enabled"] is False
    assert summary["status"] == "disabled"
    assert summary["note"] == "备份未开启"
    assert summary["last_success_at"] is None
    assert summary["last_age_sec"] is None
    assert summary["last_size_bytes"] is None
    assert summary["last_integrity"] is None
    assert summary["retention_kept"] == 0


def test_health_summary_ok_when_fresh_success(settings: Settings) -> None:
    initialize_database(settings)
    _set(settings, {"backup.enabled": True})
    _write_state(settings, {"last_success_at": NOW, "last_size_bytes": 1024, "last_integrity": "ok"})
    svc = BackupService(settings, notifier=_SpyNotifier())
    summary = svc.health_summary()
    assert summary["status"] == "ok"
    assert summary["note"] == "备份正常"
    assert summary["last_age_sec"] is not None
    assert summary["last_age_sec"] < 60
    assert summary["last_size_bytes"] == 1024
    assert summary["last_integrity"] == "ok"


def test_health_summary_stale_beyond_two_intervals(settings: Settings) -> None:
    initialize_database(settings)
    _set(settings, {"backup.enabled": True})
    _write_state(settings, {"last_success_at": OLD, "last_size_bytes": 1024, "last_integrity": "ok"})
    svc = BackupService(settings, notifier=_SpyNotifier())
    summary = svc.health_summary()
    assert summary["status"] == "stale"
    assert summary["last_age_sec"] is not None
    assert summary["last_age_sec"] > 2 * 1440 * 60


def test_health_summary_failed_when_last_attempt_later(settings: Settings) -> None:
    initialize_database(settings)
    _set(settings, {"backup.enabled": True})
    _write_state(
        settings,
        {"last_success_at": OLD, "last_failed_at": NOW, "last_error": "完整性校验失败：corrupt"},
    )
    svc = BackupService(settings, notifier=_SpyNotifier())
    summary = svc.health_summary()
    assert summary["status"] == "failed"
    assert "完整性校验失败" in summary["note"]
    assert summary["last_success_at"] == OLD


def test_health_summary_empty_state_when_enabled_no_attempt(settings: Settings) -> None:
    initialize_database(settings)
    _set(settings, {"backup.enabled": True})
    svc = BackupService(settings, notifier=_SpyNotifier())
    summary = svc.health_summary()
    assert summary["status"] is None
    assert summary["last_success_at"] is None
    assert summary["last_age_sec"] is None
    assert summary["last_size_bytes"] is None
    assert summary["last_integrity"] is None
    assert "尚未完成首轮备份" in summary["note"]
