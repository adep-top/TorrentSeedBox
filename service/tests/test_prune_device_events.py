"""D41 历史 device_crash deduped 行清理工具单测（tools/prune_device_events.py）。

覆盖：sent 永不删、keep-recent 保留最近 N、按 dedup_key 隔离、dry-run 不改库、
apply 删除并写审计、非 crash 事件不受影响、非 deduped 崩溃投递不受影响、设备过滤。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools"))

import prune_device_events as prune  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import connect, initialize_database  # noqa: E402


def _insert(
    conn: sqlite3.Connection,
    *,
    device_id: str,
    event_type: str,
    delivery: str,
    dedup_key: str,
    created_at: int,
    level: str = "info",
) -> None:
    conn.execute(
        "INSERT INTO device_events "
        "(device_id, event_type, level, message, detail, delivery, dedup_key, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (device_id, event_type, level, "msg", "{}", delivery, dedup_key, created_at),
    )


def _count(conn: sqlite3.Connection, where: str, params: list[Any] | None = None) -> int:
    row = conn.execute(f"SELECT COUNT(*) AS n FROM device_events WHERE {where}", params or []).fetchone()
    return int(row["n"])


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    settings = Settings(data_root=tmp_path / "data", gateway_secret="secret")
    initialize_database(settings)
    conn = connect(settings.db_path)
    yield conn
    conn.close()


def test_sent_rows_never_deleted(conn: sqlite3.Connection) -> None:
    for i in range(3):
        _insert(conn, device_id="sw-1", event_type="device_crash", delivery="sent",
                dedup_key="k1", created_at=100 + i, level="critical")
    for i in range(6):
        _insert(conn, device_id="sw-1", event_type="device_crash", delivery="deduped",
                dedup_key="k1", created_at=200 + i, level="critical")

    plan = prune.build_plan(conn, keep_recent=2)
    result = prune.apply_plan(conn, plan, actor="tester", backup_path=None)

    assert result["deleted"] == 4
    assert _count(conn, "delivery = 'sent' AND event_type = 'device_crash'") == 3
    assert _count(conn, "delivery = 'deduped' AND event_type = 'device_crash'") == 2


def test_keep_recent_keeps_newest_n_per_group(conn: sqlite3.Connection) -> None:
    for i in range(8):
        _insert(conn, device_id="sw-1", event_type="device_crash", delivery="deduped",
                dedup_key="k-old", created_at=100 + i)

    plan = prune.build_plan(conn, keep_recent=5)
    assert len(plan.delete_ids) == 3

    prune.apply_plan(conn, plan, actor="tester", backup_path=None)
    kept = [r["created_at"] for r in conn.execute(
        "SELECT created_at FROM device_events ORDER BY created_at")]
    assert kept == [103, 104, 105, 106, 107]


def test_groups_isolated_by_dedup_key(conn: sqlite3.Connection) -> None:
    for i in range(6):
        _insert(conn, device_id="sw-1", event_type="device_crash", delivery="deduped",
                dedup_key="k-a", created_at=100 + i)
    for i in range(6):
        _insert(conn, device_id="sw-1", event_type="device_crash", delivery="deduped",
                dedup_key="k-b", created_at=200 + i)

    plan = prune.build_plan(conn, keep_recent=3)
    by_key = {g.dedup_key: g for g in plan.groups}
    assert len(by_key["k-a"].delete_ids) == 3
    assert len(by_key["k-b"].delete_ids) == 3

    prune.apply_plan(conn, plan, actor="tester", backup_path=None)
    assert _count(conn, "dedup_key = 'k-a' AND delivery = 'deduped'") == 3
    assert _count(conn, "dedup_key = 'k-b' AND delivery = 'deduped'") == 3


def test_dry_run_does_not_modify_db(conn: sqlite3.Connection) -> None:
    for i in range(5):
        _insert(conn, device_id="sw-1", event_type="device_crash", delivery="deduped",
                dedup_key="k1", created_at=100 + i)
    before = _count(conn, "1=1")

    plan = prune.build_plan(conn, keep_recent=2)
    # dry-run 路径只出计划，不调用 apply_plan；库内行数与审计行都不应变化。
    assert len(plan.delete_ids) == 3
    assert _count(conn, "1=1") == before
    audit = conn.execute("SELECT COUNT(*) AS n FROM audit_logs").fetchone()
    assert int(audit["n"]) == 0


def test_apply_writes_audit_with_counts_and_backup(conn: sqlite3.Connection, tmp_path: Path) -> None:
    for i in range(4):
        _insert(conn, device_id="sw-1", event_type="device_crash", delivery="deduped",
                dedup_key="k1", created_at=100 + i)
    backup = tmp_path / "app.db.prune.bak"

    plan = prune.build_plan(conn, keep_recent=1)
    result = prune.apply_plan(conn, plan, actor="tester", backup_path=backup)

    assert result["deleted"] == 3
    row = conn.execute(
        "SELECT action, actor_user_id, detail FROM audit_logs WHERE id = ?",
        (result["audit_id"],),
    ).fetchone()
    assert row["action"] == prune.AUDIT_ACTION
    assert row["actor_user_id"] == "tester"
    detail = json.loads(row["detail"])
    assert detail["delete_count"] == 3
    assert detail["keep_recent"] == 1
    assert detail["backup_path"] == str(backup)
    assert detail["dry_run"] is False


def test_backup_copies_database(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path / "data", gateway_secret="secret")
    initialize_database(settings)
    src = connect(settings.db_path)
    _insert(src, device_id="sw-1", event_type="device_crash", delivery="deduped",
            dedup_key="k1", created_at=1)
    src.close()

    backup = prune.backup_database(settings.db_path, tmp_path / "bak.db")
    dst = sqlite3.connect(str(backup))
    dst.row_factory = sqlite3.Row
    try:
        n = dst.execute("SELECT COUNT(*) AS n FROM device_events").fetchone()
        assert int(n["n"]) == 1
    finally:
        dst.close()


def test_non_crash_events_untouched(conn: sqlite3.Connection) -> None:
    _insert(conn, device_id="sw-1", event_type="device_crash_parse_failed", delivery="deduped",
            dedup_key="parse:x", created_at=100)
    _insert(conn, device_id="sw-1", event_type="install_done", delivery="sent",
            dedup_key="install:1", created_at=101)
    for i in range(4):
        _insert(conn, device_id="sw-1", event_type="device_crash", delivery="deduped",
                dedup_key="k1", created_at=200 + i)

    plan = prune.build_plan(conn, keep_recent=1)
    prune.apply_plan(conn, plan, actor="tester", backup_path=None)

    assert _count(conn, "event_type = 'device_crash_parse_failed'") == 1
    assert _count(conn, "event_type = 'install_done'") == 1
    assert _count(conn, "event_type = 'device_crash' AND delivery = 'deduped'") == 1


def test_non_deduped_crash_delivery_untouched(conn: sqlite3.Connection) -> None:
    for delivery in ("failed", "skipped", "unconfigured", "pending", "rate_limited"):
        _insert(conn, device_id="sw-1", event_type="device_crash", delivery=delivery,
                dedup_key=f"k-{delivery}", created_at=100)
    for i in range(4):
        _insert(conn, device_id="sw-1", event_type="device_crash", delivery="deduped",
                dedup_key="k1", created_at=200 + i)

    plan = prune.build_plan(conn, keep_recent=1)
    prune.apply_plan(conn, plan, actor="tester", backup_path=None)

    for delivery in ("failed", "skipped", "unconfigured", "pending", "rate_limited"):
        assert _count(conn, "delivery = ?", [delivery]) == 1
    assert _count(conn, "delivery = 'deduped'") == 1


def test_device_filter_isolates_other_devices(conn: sqlite3.Connection) -> None:
    for i in range(4):
        _insert(conn, device_id="sw-target", event_type="device_crash", delivery="deduped",
                dedup_key="k1", created_at=100 + i)
    for i in range(4):
        _insert(conn, device_id="sw-other", event_type="device_crash", delivery="deduped",
                dedup_key="k2", created_at=200 + i)

    plan = prune.build_plan(conn, keep_recent=1, device="sw-target")
    prune.apply_plan(conn, plan, actor="tester", backup_path=None)

    assert _count(conn, "device_id = 'sw-target' AND delivery = 'deduped'") == 1
    assert _count(conn, "device_id = 'sw-other' AND delivery = 'deduped'") == 4
