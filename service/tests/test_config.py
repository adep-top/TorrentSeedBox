from __future__ import annotations

from pathlib import Path

import pytest

from app.config import ConfigError, load_settings
from app.main import create_app


def test_missing_or_empty_gateway_secret_fails_loud(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="ADEP_GATEWAY_SECRET"):
        load_settings({}, data_root=tmp_path)
    with pytest.raises(ConfigError, match="ADEP_GATEWAY_SECRET"):
        load_settings({"ADEP_GATEWAY_SECRET": "   "}, data_root=tmp_path)


def test_container_missing_secret_fails_loud_at_app_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADEP_GATEWAY_SECRET", raising=False)
    with pytest.raises(ConfigError, match="ADEP_GATEWAY_SECRET"):
        create_app()


def test_defaults_and_env_overrides(tmp_path: Path) -> None:
    settings = load_settings({"ADEP_GATEWAY_SECRET": " secret-value-123456 "}, data_root=tmp_path)
    assert settings.gateway_secret == "secret-value-123456"
    assert settings.gateway_max_skew_sec == 60
    assert settings.public_base_url == "https://box.adep.top"
    assert settings.db_path == tmp_path / "config" / "app.db"

    settings = load_settings(
        {
            "ADEP_GATEWAY_SECRET": "secret-value-123456",
            "TSB_GATEWAY_MAX_SKEW_SEC": "30",
            "TSB_PUBLIC_BASE_URL": "https://box.example.test/",
        },
        data_root=tmp_path,
    )
    assert settings.gateway_max_skew_sec == 30
    assert settings.public_base_url == "https://box.example.test"


def test_toml_config_loaded_and_env_wins(tmp_path: Path) -> None:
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
