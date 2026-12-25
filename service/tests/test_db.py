from __future__ import annotations

from pathlib import Path

from app.config import Settings
from app.db import (
    apply_migrations,
    connect,
    default_settings,
    initialize_database,
    read_setting,
    seed_settings,
    write_settings,
)
from app.settings import EDITABLE_SETTINGS, SETTING_DEFAULTS

TEST_SECRET = "test-gateway-secret-0123456789"


def make_settings(tmp_path: Path) -> Settings:
    return Settings(data_root=tmp_path / "data", gateway_secret=TEST_SECRET)


def table_names(path: Path) -> set[str]:
    conn = connect(path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')").fetchall()
        return {str(row["name"]) for row in rows}
    finally:
        conn.close()


def test_initialize_creates_directories_db_wal_and_tables(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    applied = initialize_database(settings)
    assert applied == [
        "001_init",
        "002_catalog",
        "003_share_limits",
        "004_seed_queue",
        "005_collections",
        "006_ops_platform",
        "007_library",
        "008_share_concurrency",
        "009_audit_logs",
        "010_devices",
        "011_device_provisioning",
        "012_device_remote_actions",
        "013_device_transfers",
        "014_device_app_exit",
        "015_device_events",
        "016_device_download_ticket_hash",
        "017_device_sd_status",
        "018_device_ticket_binding",
        "019_redact_terminal_task_urls",
        "020_device_nsz_convert",
        "021_device_nsz_stream_progress",
        "022_device_convert_eta",
        "023_device_install_bundles",
        "024_device_storage_snapshots",
        "025_device_acl",
        "026_device_observability_samples",
        "027_device_token_revert",
        "028_rate_limit_events",
        "029_device_fs_read_action",
        "030_device_media_sync",
        "031_device_media_walk_cursor",
        "032_device_job_stage_events",
        "033_device_job_convert_finished",
        "034_device_task_firmware",
        "035_device_task_picked_anchor",
        "036_device_task_clock_offset",
    ]
    for directory in (
        settings.config_dir,
        settings.cache_dir,
        settings.exports_dir,
        settings.data_dir,
        settings.state_dir,
    ):
        assert directory.is_dir()
    assert settings.db_path.is_file()

    conn = connect(settings.db_path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        versions = [row["version"] for row in conn.execute("SELECT version FROM schema_migrations")]
        assert versions == [
            "001_init",
            "002_catalog",
            "003_share_limits",
            "004_seed_queue",
            "005_collections",
            "006_ops_platform",
            "007_library",
            "008_share_concurrency",
            "009_audit_logs",
            "010_devices",
            "011_device_provisioning",
            "012_device_remote_actions",
            "013_device_transfers",
            "014_device_app_exit",
            "015_device_events",
            "016_device_download_ticket_hash",
            "017_device_sd_status",
            "018_device_ticket_binding",
            "019_redact_terminal_task_urls",
            "020_device_nsz_convert",
            "021_device_nsz_stream_progress",
            "022_device_convert_eta",
            "023_device_install_bundles",
            "024_device_storage_snapshots",
            "025_device_acl",
            "026_device_observability_samples",
            "027_device_token_revert",
            "028_rate_limit_events",
            "029_device_fs_read_action",
            "030_device_media_sync",
            "031_device_media_walk_cursor",
            "032_device_job_stage_events",
            "033_device_job_convert_finished",
            "034_device_task_firmware",
            "035_device_task_picked_anchor",
            "036_device_task_clock_offset",
        ]
        names = table_names(settings.db_path)
        assert {
            "settings",
            "catalog_sources",
            "games",
            "games_fts",
            "catalog_meta",
            "published_catalogs",
            "catalog_tombstones",
            "tasks",
            "share_links",
            "schema_migrations",
            "published_topics",
            "game_collections",
            "collection_sync_meta",
            "device_events",
            "device_install_bundles",
            "device_bundle_items",
            "device_storage_snapshots",
            "device_acl",
            "device_transfer_samples",
            "device_storage_daily",
            "device_media_sync",
            "device_media_items",
        } <= names
        game_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(games)").fetchall()
        }
        assert {"lang", "raw_json", "title_id", "lang_codes", "is_port", "metacritic", "hot_score"} <= game_columns
        task_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()
        }
        assert "auto_paused" in task_columns
        device_task_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(device_tasks)").fetchall()
        }
        assert "retries" in device_task_columns
        assert read_setting(conn, "auth.gateway_max_skew_sec") == 60
        assert read_setting(conn, "publish.public_base_url") == "https://box.adep.top"
        assert read_setting(conn, "bt.listen_port") == 6881
    finally:
        conn.close()


def test_initialize_is_idempotent_and_keeps_user_settings(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"bt.listen_port": 6999, "custom.flag": {"a": 1}})
    finally:
        conn.close()

    assert initialize_database(settings) == []
    conn = connect(settings.db_path)
    try:
        assert apply_migrations(conn) == []
        assert read_setting(conn, "bt.listen_port") == 6999
        assert read_setting(conn, "custom.flag") == {"a": 1}
        assert read_setting(conn, "missing.key") is None
    finally:
        conn.close()


def test_migration_foreign_keys_and_share_links_schema(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (btih, title, magnet, save_path, added_at, updated_at) "
            "VALUES ('abc', 't', 'magnet:?xt=urn:btih:abc', 'data/abc', 1, 1)"
        )
        task_id = conn.execute("SELECT id FROM tasks WHERE btih = 'abc'").fetchone()[0]
        conn.execute(
            "INSERT INTO share_links (task_id, token, created_at) VALUES (?, 'tok', 1)",
            (task_id,),
        )
        assert conn.execute("SELECT COUNT(*) FROM share_links").fetchone()[0] == 1
        # 外键开启：不存在的 task_id 被拒绝
        try:
            conn.execute(
                "INSERT INTO share_links (task_id, token, created_at) VALUES (9999, 'bad', 1)"
            )
        except Exception as error:  # sqlite3.IntegrityError
            assert "FOREIGN KEY" in str(error)
        else:
            raise AssertionError("expected FOREIGN KEY constraint failure")
    finally:
        conn.close()


def test_apply_migrations_ignores_appledouble_files(tmp_path: Path) -> None:
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "001_demo.sql").write_text("CREATE TABLE demo (id INTEGER PRIMARY KEY);", encoding="utf-8")
    (migrations / "._001_demo.sql").write_bytes(b"\x00\x05\x16\x07binary-appledouble\xa3")
    conn = connect(tmp_path / "app.db")
    try:
        assert apply_migrations(conn, migrations) == ["001_demo"]
        assert conn.execute("SELECT COUNT(*) FROM demo").fetchone()[0] == 0
        assert apply_migrations(conn, migrations) == []
    finally:
        conn.close()


def test_seed_covers_all_editable_settings_and_values_match_defaults(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    seed = default_settings(settings)
    assert set(EDITABLE_SETTINGS) <= set(seed)
    for key in EDITABLE_SETTINGS:
        assert seed[key] == SETTING_DEFAULTS[key], f"seed/default 不一致: {key}"


def test_seed_persists_retry_scope_keys_with_default_values(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        seed_settings(conn, settings)
        for key in (
            "automation.retry_devices",
            "automation.retry_actions",
            "automation.retry_window_sec",
            "automation.retry_max_concurrent",
        ):
            assert read_setting(conn, key) == SETTING_DEFAULTS[key], key
    finally:
        conn.close()
