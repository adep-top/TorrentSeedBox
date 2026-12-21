from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from app.config import ConfigError, load_settings
from app.main import create_app
from app.passwords import hash_password, verify_password


def test_gateway_mode_missing_or_empty_secret_fails_loud(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="ADEP_GATEWAY_SECRET"):
        load_settings({"TSB_AUTH_MODE": "gateway"}, data_root=tmp_path)
    with pytest.raises(ConfigError, match="ADEP_GATEWAY_SECRET"):
        load_settings({"TSB_AUTH_MODE": "gateway", "ADEP_GATEWAY_SECRET": "   "}, data_root=tmp_path)
    with pytest.raises(ConfigError, match="ADEP_GATEWAY_SECRET"):
        load_settings({"TSB_GATEWAY_SECRET": "   "}, data_root=tmp_path)


def test_container_missing_auth_config_fails_loud_at_app_factory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (
        "ADEP_GATEWAY_SECRET",
        "TSB_GATEWAY_SECRET",
        "TSB_ADMIN_PASSWORD",
        "TSB_ADMIN_PASSWORD_HASH",
        "TSB_AUTH_MODE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TSB_DATA_ROOT", str(tmp_path))
    with pytest.raises(ConfigError, match="TSB_ADMIN_PASSWORD"):
        create_app()


def test_auto_mode_picks_gateway_when_secret_present_and_standalone_otherwise(tmp_path: Path) -> None:
    gateway = load_settings({"ADEP_GATEWAY_SECRET": " secret-value-123456 "}, data_root=tmp_path)
    assert gateway.auth_mode == "gateway"
    assert gateway.gateway_secret == "secret-value-123456"
    assert gateway.gateway_max_skew_sec == 60
    assert gateway.public_base_url == "https://box.adep.top"
    assert gateway.db_path == tmp_path / "config" / "app.db"

    with pytest.raises(ConfigError, match="TSB_ADMIN_PASSWORD"):
        load_settings({}, data_root=tmp_path)

    standalone = load_settings(
        {"TSB_ADMIN_PASSWORD": "admin-password"}, data_root=tmp_path
    )
    assert standalone.auth_mode == "standalone"
    assert standalone.gateway_secret == ""
    assert standalone.public_base_url == "http://localhost:8080"
    assert verify_password("admin-password", standalone.admin_password_hash)
    assert not verify_password("wrong", standalone.admin_password_hash)


def test_gateway_env_overrides_and_toml_config(tmp_path: Path) -> None:
    settings = load_settings(
        {
            "TSB_GATEWAY_SECRET": "neutral-secret-value",
            "TSB_GATEWAY_MAX_SKEW_SEC": "30",
            "TSB_PUBLIC_BASE_URL": "https://box.example.test/",
        },
        data_root=tmp_path,
    )
    assert settings.auth_mode == "gateway"
    assert settings.gateway_secret == "neutral-secret-value"
    assert settings.gateway_max_skew_sec == 30
    assert settings.public_base_url == "https://box.example.test"

    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "config.toml").write_text(
        '[gateway]\nmax_skew_sec = 45\n[publish]\npublic_base_url = "https://toml.example.test/"\n',
        encoding="utf-8",
    )
    from_file = load_settings({"ADEP_GATEWAY_SECRET": "secret-value-123456"}, data_root=tmp_path)
    assert from_file.gateway_max_skew_sec == 45
    assert from_file.public_base_url == "https://toml.example.test"

    from_env = load_settings(
        {
            "ADEP_GATEWAY_SECRET": "secret-value-123456",
            "TSB_GATEWAY_MAX_SKEW_SEC": "90",
            "TSB_PUBLIC_BASE_URL": "https://env.example.test",
        },
        data_root=tmp_path,
    )
    assert from_env.gateway_max_skew_sec == 90
    assert from_env.public_base_url == "https://env.example.test"


def test_standalone_password_hash_session_secret_and_persistence(tmp_path: Path) -> None:
    password = "correct horse battery staple"
    settings = load_settings(
        {
            "TSB_AUTH_MODE": "standalone",
            "TSB_ADMIN_PASSWORD_HASH": hash_password(password),
            "TSB_PUBLIC_BASE_URL": "https://seedbox.example.test/",
            "TSB_SESSION_TTL_HOURS": "24",
        },
        data_root=tmp_path,
    )
    assert settings.auth_mode == "standalone"
    assert settings.admin_password_hash.startswith("pbkdf2_sha256$")
    assert verify_password(password, settings.admin_password_hash)
    assert settings.public_base_url == "https://seedbox.example.test"
    assert settings.session_ttl_sec == 24 * 3600
    assert len(settings.session_secret) >= 32
    secret_file = tmp_path / "config" / "session_secret"
    assert secret_file.is_file()
    assert secret_file.read_text(encoding="utf-8").strip() == settings.session_secret
    if os.name == "posix":
        assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600

    # 未显式配置会话密钥时复用已生成的文件
    again = load_settings(
        {"TSB_AUTH_MODE": "standalone", "TSB_ADMIN_PASSWORD": "another-password"},
        data_root=tmp_path,
    )
    assert again.session_secret == settings.session_secret

    explicit = load_settings(
        {
            "TSB_AUTH_MODE": "standalone",
            "TSB_ADMIN_PASSWORD": "another-password",
            "TSB_SESSION_SECRET": "explicit-session-secret-0123456789",
        },
        data_root=tmp_path,
    )
    assert explicit.session_secret == "explicit-session-secret-0123456789"


def test_standalone_config_toml_and_validation(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "config.toml").write_text(
        '[auth]\nmode = "standalone"\nadmin_password = "from-toml"\n'
        'session_secret = "toml-session-secret-0123456789"\nsession_ttl_hours = 12\n',
        encoding="utf-8",
    )
    settings = load_settings({}, data_root=tmp_path)
    assert settings.auth_mode == "standalone"
    assert verify_password("from-toml", settings.admin_password_hash)
    assert settings.session_secret == "toml-session-secret-0123456789"
    assert settings.session_ttl_sec == 12 * 3600

    with pytest.raises(ConfigError, match="TSB_AUTH_MODE"):
        load_settings({"TSB_AUTH_MODE": "invalid"}, data_root=tmp_path)
    with pytest.raises(ConfigError, match="admin_password_hash"):
        load_settings(
            {"TSB_AUTH_MODE": "standalone", "TSB_ADMIN_PASSWORD_HASH": "not-a-hash"},
            data_root=tmp_path,
        )
    with pytest.raises(ConfigError, match="TSB_SESSION_SECRET"):
        load_settings(
            {
                "TSB_AUTH_MODE": "standalone",
                "TSB_ADMIN_PASSWORD": "pw",
                "TSB_SESSION_SECRET": "short",
            },
            data_root=tmp_path,
        )
    with pytest.raises(ConfigError, match="session_ttl_hours"):
        load_settings(
            {
                "TSB_AUTH_MODE": "standalone",
                "TSB_ADMIN_PASSWORD": "pw",
                "TSB_SESSION_TTL_HOURS": "0",
            },
            data_root=tmp_path,
        )


@pytest.mark.parametrize(
    ("env", "pattern"),
    [
        ({"ADEP_GATEWAY_SECRET": "s", "TSB_GATEWAY_MAX_SKEW_SEC": "0"}, "gateway_max_skew_sec"),
        ({"ADEP_GATEWAY_SECRET": "s", "TSB_GATEWAY_MAX_SKEW_SEC": "9999"}, "gateway_max_skew_sec"),
        ({"ADEP_GATEWAY_SECRET": "s", "TSB_GATEWAY_MAX_SKEW_SEC": "abc"}, "gateway_max_skew_sec"),
        ({"ADEP_GATEWAY_SECRET": "s", "TSB_PUBLIC_BASE_URL": "box.example.test"}, "public_base_url"),
    ],
)
def test_invalid_configuration_fails_loud(
    tmp_path: Path, env: dict[str, str], pattern: str
) -> None:
    with pytest.raises(ConfigError, match=pattern):
        load_settings(env, data_root=tmp_path)


def test_relative_data_root_rejected() -> None:
    with pytest.raises(ConfigError, match="TSB_DATA_ROOT"):
        load_settings({"ADEP_GATEWAY_SECRET": "s", "TSB_DATA_ROOT": "relative/path"})


def test_admin_email_default_and_env_override(tmp_path: Path) -> None:
    default = load_settings({"ADEP_GATEWAY_SECRET": "s"}, data_root=tmp_path)
    assert default.is_admin_email("adep@foxmail.com")
    assert default.is_admin_email("  ADEP@Foxmail.COM ")
    assert not default.is_admin_email("guest@example.test")

    overridden = load_settings(
        {"ADEP_GATEWAY_SECRET": "s", "TSB_ADMIN_EMAILS": "owner@x.test, ops@x.test"},
        data_root=tmp_path,
    )
    assert overridden.is_admin_email("owner@x.test")
    assert overridden.is_admin_email("OPS@X.TEST")
    assert not overridden.is_admin_email("adep@foxmail.com")