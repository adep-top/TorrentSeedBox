"""配置加载（S1）：环境变量 + `<data-root>/config/config.toml`。

`ADEP_GATEWAY_SECRET` 由 adep Agent 按 `secretRefs: ["ADEP_GATEWAY_SECRET"]` 注入
（与 Hub `BOX_GATEWAY_SECRET` 同值）；缺失或为空必须 fail loud，不自动生成、不落库、不打印。
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

DEFAULT_DATA_ROOT = "/var/lib/torrentseedbox"
DEFAULT_PUBLIC_BASE_URL = "https://box.adep.top"
DEFAULT_MAX_SKEW_SEC = 60
MIN_MAX_SKEW_SEC = 1
MAX_MAX_SKEW_SEC = 3600


class ConfigError(RuntimeError):
    """启动配置非法（fail loud）。"""


@dataclass(frozen=True)
class Settings:
    data_root: Path
    gateway_secret: str
    gateway_max_skew_sec: int = DEFAULT_MAX_SKEW_SEC
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL
    static_dir: Path | None = None
    feishu_webhook: str | None = None

    @property
    def config_dir(self) -> Path:
        return self.data_root / "config"

    @property
    def db_path(self) -> Path:
        return self.config_dir / "app.db"

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def cache_dir(self) -> Path:
        return self.data_root / "cache"

    @property
    def exports_dir(self) -> Path:
        return self.data_root / "exports"

    @property
    def data_dir(self) -> Path:
        return self.data_root / "data"

    @property
    def state_dir(self) -> Path:
        return self.data_root / "state"

    @property
    def frontend_dir(self) -> Path:
        """前端构建产物目录（默认 `/app/static`；本地/测试可用 `TSB_STATIC_DIR` 或传入 `static_dir`）。"""
        if self.static_dir is not None:
            return Path(self.static_dir)
        return Path(__file__).resolve().parent.parent / "static"

    def ensure_directories(self) -> None:
        for directory in (
            self.config_dir,
            self.cache_dir,
            self.exports_dir,
            self.data_dir,
            self.state_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with path.open("rb") as handle:
            parsed = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as cause:
        raise ConfigError(f"读取配置文件失败（{path}）：{cause}") from cause
    if not isinstance(parsed, dict):
        raise ConfigError(f"配置文件格式非法（{path}）：顶层须为表")
    return parsed


def _parse_skew(raw: Any, source: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        raise ConfigError(f"gateway_max_skew_sec 非法（{source}）：{raw!r}（须为整数）")
    try:
        value = int(raw)
    except (TypeError, ValueError) as cause:
        raise ConfigError(f"gateway_max_skew_sec 非法（{source}）：{raw!r}（须为整数）") from cause
    if value < MIN_MAX_SKEW_SEC or value > MAX_MAX_SKEW_SEC:
        raise ConfigError(
            f"gateway_max_skew_sec 超出范围（{source}）：{value}（仅 {MIN_MAX_SKEW_SEC}~{MAX_MAX_SKEW_SEC}）"
        )
    return value


def _parse_public_base_url(raw: Any, source: str) -> str:
    if not isinstance(raw, str):
        raise ConfigError(f"public_base_url 非法（{source}）：须为字符串")
    value = raw.strip().rstrip("/")
    if value == "" or not (value.startswith("http://") or value.startswith("https://")):
        raise ConfigError(f"public_base_url 非法（{source}）：{raw!r}（须为 http(s):// 开头）")
    return value


def load_settings(
    env: Mapping[str, str] | None = None,
    *,
    data_root: Path | None = None,
) -> Settings:
    """从环境变量与配置文件构造 Settings；`ADEP_GATEWAY_SECRET` 缺失/为空抛 ConfigError。"""
    source_env = os.environ if env is None else env
    secret_raw = source_env.get("ADEP_GATEWAY_SECRET")
    if secret_raw is None or secret_raw.strip() == "":
        raise ConfigError(
            "ADEP_GATEWAY_SECRET 未配置或为空：Service 需要与 Hub BOX_GATEWAY_SECRET 同值的共享密钥"
            "（adep Agent 按 secretRefs: [\"ADEP_GATEWAY_SECRET\"] 注入）"
        )
    secret = secret_raw.strip()

    if data_root is not None:
        resolved_root = data_root
    else:
        root_raw = (source_env.get("TSB_DATA_ROOT") or "").strip() or DEFAULT_DATA_ROOT
        resolved_root = Path(root_raw).expanduser()
    if not resolved_root.is_absolute():
        raise ConfigError(f"TSB_DATA_ROOT 须为绝对路径：{resolved_root}")
    resolved_root = resolved_root.resolve(strict=False)

    config = _read_toml(resolved_root / "config" / "config.toml")
    gateway_section = config.get("gateway") if isinstance(config.get("gateway"), dict) else {}
    publish_section = config.get("publish") if isinstance(config.get("publish"), dict) else {}
    alert_section = config.get("alert") if isinstance(config.get("alert"), dict) else {}

    webhook_raw: Any = alert_section.get("feishu_webhook", "")
    if "TSB_FEISHU_WEBHOOK" in source_env and source_env["TSB_FEISHU_WEBHOOK"].strip() != "":
        webhook_raw = source_env["TSB_FEISHU_WEBHOOK"].strip()
    feishu_webhook: str | None = None
    if isinstance(webhook_raw, str) and webhook_raw.strip():
        value = webhook_raw.strip()
        if value.startswith("https://") or value.startswith("http://"):
            feishu_webhook = value

    skew_raw: Any = gateway_section.get("max_skew_sec", DEFAULT_MAX_SKEW_SEC)
    skew_source = "config.toml"
    if "TSB_GATEWAY_MAX_SKEW_SEC" in source_env and source_env["TSB_GATEWAY_MAX_SKEW_SEC"].strip() != "":
        skew_raw = source_env["TSB_GATEWAY_MAX_SKEW_SEC"].strip()
        skew_source = "TSB_GATEWAY_MAX_SKEW_SEC"
    max_skew = _parse_skew(skew_raw, skew_source)

    public_raw: Any = publish_section.get("public_base_url", DEFAULT_PUBLIC_BASE_URL)
    public_source = "config.toml"
    if "TSB_PUBLIC_BASE_URL" in source_env and source_env["TSB_PUBLIC_BASE_URL"].strip() != "":
        public_raw = source_env["TSB_PUBLIC_BASE_URL"].strip()
        public_source = "TSB_PUBLIC_BASE_URL"
    public_base_url = _parse_public_base_url(public_raw, public_source)

    static_raw = (source_env.get("TSB_STATIC_DIR") or "").strip()
    static_dir: Path | None = None
    if static_raw:
        static_dir = Path(static_raw).expanduser().resolve(strict=False)

    return Settings(
        data_root=resolved_root,
        gateway_secret=secret,
        gateway_max_skew_sec=max_skew,
        public_base_url=public_base_url,
        static_dir=static_dir,
        feishu_webhook=feishu_webhook,
    )
