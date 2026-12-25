"""SQLite（Volume 内 config/app.db，WAL）初始化/迁移与默认设置种子（S1）。"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .config import Settings
from .trackers import DEFAULT_PUBLIC_TRACKERS

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def connect(db_path: Path) -> sqlite3.Connection:
    """打开 SQLite 连接并设置 WAL / 外键 / busy_timeout。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _ensure_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version TEXT PRIMARY KEY,"
        " applied_at INTEGER NOT NULL"
        ")"
    )


def apply_migrations(conn: sqlite3.Connection, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    """按文件名顺序应用未执行的 `.sql` 迁移；返回本次应用的版本列表。"""
    _ensure_migrations_table(conn)
    applied_rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    applied = {str(row["version"]) for row in applied_rows}
    newly_applied: list[str] = []
    files = sorted(
        (path for path in migrations_dir.glob("*.sql") if not path.name.startswith("._")),
        key=lambda item: item.name,
    )
    for path in files:
        version = path.stem
        if version in applied:
            continue
        sql = path.read_text(encoding="utf-8")
        conn.executescript(sql)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            (version, int(time.time())),
        )
        newly_applied.append(version)
    return newly_applied


def default_settings(settings: Settings) -> dict[str, Any]:
    """docs/04-data-model.md §二 settings 默认值（JSON 值存 TEXT）。"""
    return {
        "bt.listen_port": 6881,
        "bt.dht": True,
        "bt.pex": True,
        "bt.lsd": True,
        "bt.upnp": True,
        "bt.global_download_limit": 0,
        "bt.global_upload_limit": 0,
        "bt.max_active_downloads": 3,
        "bt.max_active_seeds": 0,
        "bt.seed_after_download": True,
        "bt.auto_public_trackers": True,
        "bt.extra_trackers": list(DEFAULT_PUBLIC_TRACKERS),
        "bt.min_free_space_gb": 50,
        "bt.slow_skip_hours": 6,
        "bt.seed_ratio_limit": 0.0,
        "bt.seed_time_limit_hours": 0,
        "catalog.sync_interval_hours": 12,
        "catalog.default_lang": "zh_hans",
        "publish.enabled": True,
        "publish.public_base_url": settings.public_base_url,
        "publish.languages": ["zh_hans"],
        "publish.access_token_enabled": False,
        "publish.auto_publish": True,
        "publish.keep_releases": 5,
        "alert.enabled": True,
        "alert.cooldown_minutes": 15,
        "notify.enabled": True,
        "notify.on_install": True,
        "notify.on_device_state": True,
        "notify.on_transfer": True,
        "notify.on_screenshot_fail": True,
        "notify.rate_limit_per_minute": 20,
        "notify.dedup_window_sec": 600,
        "notify.device_offline_cooldown_minutes": 360,
        "automation.retry_failed": False,
        "automation.max_retries": 1,
        "automation.timeout_cleanup_sec": 1800,
        "automation.on_install_done_action": "none",
        "automation.retry_devices": [],
        "automation.retry_actions": [],
        "automation.retry_window_sec": 0,
        "automation.retry_max_concurrent": 2,
        "alert.device_enabled": True,
        "alert.device_offline_after_sec": 90,
        "alert.device_storage_free_mb": 2048,
        "alert.device_convert_fail_rate": 0.5,
        "alert.device_min_samples": 3,
        "alert.device_convert_duration_sec": 1800,
        "alert.device_consecutive_failures": 3,
        "alert.device_cooldown_minutes": 30,
        "alert.device_silenced": [],
        "channel.gap_budget_sec": 28,
        "channel.suspect_gap_sec": 84,
        "channel.sleep_gap_sec": 300,
        "channel.stale_last_seen_sec": 90,
        "channel.backlog_report_sec": 60,
        "channel.min_samples": 3,
        "channel.alert_enabled": True,
        "channel.alert_cooldown_minutes": 360,
        "clock.notice_sec": 5,
        "clock.warn_sec": 120,
        "clock.alert_enabled": True,
        "clock.alert_cooldown_minutes": 720,
        "maintenance.cleanup_enabled": False,
        "maintenance.dry_run": True,
        "maintenance.retention_days": 14,
        "maintenance.cleanup_scopes": ["convert_products"],
        "maintenance.storage_enabled": False,
        "maintenance.storage_free_mb": 2048,
        "maintenance.storage_free_pct": 10,
        "maintenance.offline_enabled": False,
        "maintenance.offline_after_sec": 90,
        "maintenance.alert_cooldown_minutes": 30,
        "media.auto_sync_enabled": False,
        "media.auto_sync_interval_minutes": 360,
        "media.auto_sync_subdir": "",
        "media.auto_sync_limit": 0,
        "backup.enabled": False,
        "backup.interval_minutes": 1440,
        "backup.keep_days": 7,
        "backup.dir": "",
        "backup.alert_cooldown_minutes": 30,
        "share.default_expire_days": 0,
        "share.global_download_limit": 0,
        "share.max_concurrent_downloads": 0,
        "auth.gateway_max_skew_sec": settings.gateway_max_skew_sec,
    }


def seed_settings(conn: sqlite3.Connection, settings: Settings) -> None:
    now = int(time.time())
    for key, value in default_settings(settings).items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
            (key, json.dumps(value, ensure_ascii=False), now),
        )


def initialize_database(settings: Settings) -> list[str]:
    """建目录、迁移、写默认设置；幂等。返回本次应用的迁移版本。"""
    settings.ensure_directories()
    conn = connect(settings.db_path)
    try:
        applied = apply_migrations(conn)
        seed_settings(conn, settings)
        return applied
    finally:
        conn.close()


def read_setting(conn: sqlite3.Connection, key: str) -> Any | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    return json.loads(str(row["value"]))


def write_settings(conn: sqlite3.Connection, values: Mapping[str, Any]) -> None:
    now = int(time.time())
    for key, value in values.items():
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), now),
        )
