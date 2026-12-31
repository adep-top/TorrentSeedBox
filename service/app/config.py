"""配置加载：环境变量 + `<data-root>/config/config.toml`。

鉴权模式（`TSB_AUTH_MODE`）：
- `auto`（默认）：配置了网关密钥（`ADEP_GATEWAY_SECRET` / `TSB_GATEWAY_SECRET`）时走 `gateway`，否则 `standalone`；
- `gateway`：部署在 adep 平台，由 Hub 网关注入 `X-Adep-*` 身份签名，密钥缺失/为空必须 fail loud；
- `standalone`：独立部署，内置管理员密码登录（`TSB_ADMIN_PASSWORD` / `TSB_ADMIN_PASSWORD_HASH`），
  会话 Cookie 签名密钥取 `TSB_SESSION_SECRET` 或自动生成并保存在 `<data-root>/config/session_secret`（0600）。

密钥只从环境变量 / 配置文件 / 数据根文件读取，不自动生成网关密钥、不写日志、不落库。
"""

from __future__ import annotations

import os
import re
import secrets
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .passwords import hash_password, is_password_hash

DEFAULT_DATA_ROOT = "/var/lib/torrentseedbox"
# adep 网关部署沿用既有默认；独立部署默认本机地址，可用 TSB_PUBLIC_BASE_URL 覆盖。
DEFAULT_GATEWAY_PUBLIC_BASE_URL = "https://box.adep.top"
DEFAULT_STANDALONE_PUBLIC_BASE_URL = "http://localhost:8080"
# Settings 默认与默认鉴权模式（gateway）一致；独立模式在 load_settings 中取 DEFAULT_STANDALONE_PUBLIC_BASE_URL。
DEFAULT_PUBLIC_BASE_URL = DEFAULT_GATEWAY_PUBLIC_BASE_URL
DEFAULT_MAX_SKEW_SEC = 60
MIN_MAX_SKEW_SEC = 1
MAX_MAX_SKEW_SEC = 3600
DEFAULT_SESSION_TTL_HOURS = 168
MIN_SESSION_TTL_HOURS = 1
MAX_SESSION_TTL_HOURS = 8760
AUTH_MODE_AUTO = "auto"
AUTH_MODE_GATEWAY = "gateway"
AUTH_MODE_STANDALONE = "standalone"
VALID_AUTH_MODES = (AUTH_MODE_AUTO, AUTH_MODE_GATEWAY, AUTH_MODE_STANDALONE)
SESSION_SECRET_FILE_NAME = "session_secret"
# 网关模式下具备管理（写）权限的账号邮箱；其余已登录账号只读。
DEFAULT_ADMIN_EMAIL = "adep@foxmail.com"

# 设备相册候选根（探测顺序即元组顺序）：真机实测有效根优先，历史 emuMMC 路径作为候选。
# 可经 config.toml `[media] album_roots`（列表）或环境变量 `TSB_MEDIA_ALBUM_ROOTS`（逗号分隔）覆盖；
# 非法配置整体拒绝并回退到本默认值（见 `_parse_album_roots`）。
DEFAULT_ALBUM_ROOTS: tuple[str, ...] = ("/Nintendo/Album", "/emuMMC/SD00/Nintendo/Album")
# 相册根路径白名单前缀（防止配置穿越到设备侧其他分区）。
_ALBUM_ROOT_PREFIX_WHITELIST = ("/Nintendo/", "/emuMMC/SD00/", "/emuMMC/SD01/")
_ALBUM_ROOT_SEG_RE = re.compile(r"^[^/\\\x00-\x1f\.][^/\\\x00-\x1f]*$")


def _validate_album_root_entry(raw: Any) -> str:
    """校验单个相册根条目：绝对路径、无 `.`/`..`/空段、字符合法、前缀在白名单内。"""
    if not isinstance(raw, str):
        raise ValueError("album root 须为字符串")
    value = raw.strip().rstrip("/")
    if not value:
        raise ValueError("album root 不能为空串")
    if not value.startswith("/"):
        raise ValueError("album root 须为绝对路径")
    segments = value[1:].split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise ValueError("album root 含路径穿越段")
    for seg in segments:
        if not _ALBUM_ROOT_SEG_RE.fullmatch(seg):
            raise ValueError("album root 含非法字符段")
    if not any(value == prefix.rstrip("/") or value.startswith(prefix) for prefix in _ALBUM_ROOT_PREFIX_WHITELIST):
        raise ValueError("album root 前缀不在白名单内")
    return value


def _parse_album_roots(raw: Any) -> tuple[str, ...]:
    """解析相册候选根列表；任一非法或整体类型不符 → 回退默认值（不 fail loud）。

    接受 toml 列表或逗号分隔字符串；空配置回退默认；同值保序去重。
    """
    if raw is None:
        return DEFAULT_ALBUM_ROOTS
    if isinstance(raw, str):
        entries = [part for part in raw.split(",")]
    elif isinstance(raw, list):
        entries = list(raw)
    else:
        return DEFAULT_ALBUM_ROOTS
    roots: list[str] = []
    for entry in entries:
        try:
            roots.append(_validate_album_root_entry(entry))
        except ValueError:
            return DEFAULT_ALBUM_ROOTS
    deduped: list[str] = []
    seen: set[str] = set()
    for root in roots:
        if root not in seen:
            seen.add(root)
            deduped.append(root)
    return tuple(deduped) if deduped else DEFAULT_ALBUM_ROOTS


def _normalize_email(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    return raw.strip().lower()


def _parse_admin_emails(raw: Any, source: str) -> frozenset[str]:
    """解析管理员邮箱清单：环境变量逗号分隔，或 toml 列表；非法条目跳过并保证至少默认值。"""
    items: list[str] = []
    if isinstance(raw, str):
        items = [part for part in raw.split(",")]
    elif isinstance(raw, list):
        items = [str(part) for part in raw]
    else:
        raise ConfigError(f"admin_emails 非法（{source}）：须为邮箱字符串或邮箱列表")
    normalized = {_normalize_email(item) for item in items}
    normalized.discard("")
    if not normalized:
        normalized = {DEFAULT_ADMIN_EMAIL}
    return frozenset(normalized)


class ConfigError(RuntimeError):
    """启动配置非法（fail loud）。"""


@dataclass(frozen=True)
class Settings:
    data_root: Path
    gateway_secret: str = ""
    gateway_max_skew_sec: int = DEFAULT_MAX_SKEW_SEC
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL
    static_dir: Path | None = None
    feishu_webhook: str | None = None
    auth_mode: str = AUTH_MODE_GATEWAY
    admin_password_hash: str = ""
    session_secret: str = ""
    session_ttl_sec: int = DEFAULT_SESSION_TTL_HOURS * 3600
    admin_emails: frozenset[str] = frozenset({DEFAULT_ADMIN_EMAIL})
    auth_hub_url: str = ""
    device_assets_dir: Path | None = None
    album_roots: tuple[str, ...] = DEFAULT_ALBUM_ROOTS

    def is_admin_email(self, email: str | None) -> bool:
        """网关模式下，邮箱是否在管理员白名单内（大小写不敏感、去空白）。"""
        return _normalize_email(email) in self.admin_emails

    @property
    def auth_hub_base_url(self) -> str:
        """Hub 统一登录基址（gateway 模式退出登录/切换账号时调用 Hub 登出接口）。

        优先使用显式配置（`TSB_AUTH_HUB_URL` / `config.toml [auth].hub_url`）；
        未配置时按 adep 网关约定由 `box.<域名>` 形式的公网地址推导同源 `<域名>`。
        无法推导返回空串。
        """
        if self.auth_hub_url:
            return self.auth_hub_url.rstrip("/")
        parsed = urlparse(self.public_base_url)
        host = parsed.hostname or ""
        if host.startswith("box.") and len(host) > 4:
            netloc = host[4:]
            if parsed.port:
                netloc = f"{netloc}:{parsed.port}"
            return f"{parsed.scheme}://{netloc}"
        return ""

    @property
    def app_secret(self) -> str:
        """应用内签名密钥：网关模式用共享密钥，独立模式用会话密钥。"""
        return self.gateway_secret if self.auth_mode == AUTH_MODE_GATEWAY else self.session_secret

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
    def resolved_device_assets_dir(self) -> Path:
        """设备端部署文件目录（默认仓库内 `device-agent/dist`，可用 `TSB_DEVICE_ASSETS_DIR` 覆盖）。"""
        if self.device_assets_dir is not None:
            return Path(self.device_assets_dir)
        return Path(__file__).resolve().parents[2] / "device-agent" / "dist"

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


def _parse_hub_url(raw: Any, source: str) -> str:
    """解析 Hub 统一登录基址；空串表示未配置（运行时按 box.<域> 推导）。"""
    if not isinstance(raw, str):
        raise ConfigError(f"hub_url 非法（{source}）：须为字符串")
    value = raw.strip().rstrip("/")
    if value == "":
        return ""
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigError(f"hub_url 非法（{source}）：{raw!r}（须为 http(s):// 开头）")
    return value


def _parse_session_ttl_hours(raw: Any, source: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        raise ConfigError(f"session_ttl_hours 非法（{source}）：{raw!r}（须为整数）")
    try:
        value = int(raw)
    except (TypeError, ValueError) as cause:
        raise ConfigError(f"session_ttl_hours 非法（{source}）：{raw!r}（须为整数）") from cause
    if value < MIN_SESSION_TTL_HOURS or value > MAX_SESSION_TTL_HOURS:
        raise ConfigError(
            f"session_ttl_hours 超出范围（{source}）：{value}"
            f"（仅 {MIN_SESSION_TTL_HOURS}~{MAX_SESSION_TTL_HOURS}）"
        )
    return value


def _env_or_toml(
    env: Mapping[str, str], env_name: str, section: Mapping[str, Any], key: str, default: Any
) -> tuple[Any, str]:
    if env_name in env and str(env[env_name]).strip() != "":
        return str(env[env_name]).strip(), env_name
    if key in section:
        return section[key], f"config.toml [auth].{key}"
    return default, "默认值"


def _load_or_create_session_secret(config_dir: Path) -> str:
    path = config_dir / SESSION_SECRET_FILE_NAME
    try:
        if path.exists():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value
            raise ConfigError(f"会话密钥文件为空：{path}")
        config_dir.mkdir(parents=True, exist_ok=True)
        value = secrets.token_hex(32)
        # 先以 0600 创建文件再写入，避免短暂宽权限窗口。
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(value + "\n")
        except Exception:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return value
    except ConfigError:
        raise
    except OSError as cause:
        raise ConfigError(
            f"无法读取或创建会话密钥文件 {path}：{cause}（请设置 TSB_SESSION_SECRET 或确保数据根可写）"
        ) from cause


def load_settings(
    env: Mapping[str, str] | None = None,
    *,
    data_root: Path | None = None,
) -> Settings:
    """从环境变量与配置文件构造 Settings。

    鉴权模式为 `gateway` 时 `ADEP_GATEWAY_SECRET`（或 `TSB_GATEWAY_SECRET`）缺失/为空抛 ConfigError；
    为 `standalone` 时需配置管理员密码（`TSB_ADMIN_PASSWORD` 或 `TSB_ADMIN_PASSWORD_HASH`），缺失抛 ConfigError。
    """
    source_env = os.environ if env is None else env

    if data_root is not None:
        resolved_root = data_root
    else:
        root_raw = (source_env.get("TSB_DATA_ROOT") or "").strip() or DEFAULT_DATA_ROOT
        resolved_root = Path(root_raw).expanduser()
    if not resolved_root.is_absolute():
        raise ConfigError(f"TSB_DATA_ROOT 须为绝对路径：{resolved_root}")
    resolved_root = resolved_root.resolve(strict=False)

    config = _read_toml(resolved_root / "config" / "config.toml")
    gateway_raw = config.get("gateway")
    gateway_section = gateway_raw if isinstance(gateway_raw, dict) else {}
    publish_raw = config.get("publish")
    publish_section = publish_raw if isinstance(publish_raw, dict) else {}
    alert_raw = config.get("alert")
    alert_section = alert_raw if isinstance(alert_raw, dict) else {}
    auth_raw = config.get("auth")
    auth_section = auth_raw if isinstance(auth_raw, dict) else {}

    gateway_secret_raw = ""
    for name in ("ADEP_GATEWAY_SECRET", "TSB_GATEWAY_SECRET"):
        candidate = source_env.get(name)
        if candidate is not None and candidate.strip() != "":
            gateway_secret_raw = candidate.strip()
            break
    gateway_secret = gateway_secret_raw

    mode_raw, mode_source = _env_or_toml(
        source_env, "TSB_AUTH_MODE", auth_section, "mode", AUTH_MODE_AUTO
    )
    mode_value = str(mode_raw or "").strip().lower() or AUTH_MODE_AUTO
    if mode_value not in VALID_AUTH_MODES:
        raise ConfigError(
            f"TSB_AUTH_MODE 非法（{mode_source}）：{mode_raw!r}（可选：auto / gateway / standalone）"
        )
    if mode_value == AUTH_MODE_AUTO:
        auth_mode = AUTH_MODE_GATEWAY if gateway_secret else AUTH_MODE_STANDALONE
    else:
        auth_mode = mode_value

    admin_password_hash = ""
    session_secret = ""
    session_ttl_sec = DEFAULT_SESSION_TTL_HOURS * 3600
    if auth_mode == AUTH_MODE_GATEWAY:
        if not gateway_secret:
            raise ConfigError(
                "ADEP_GATEWAY_SECRET 未配置或为空：gateway 模式（adep 平台部署）需要与 Hub "
                "BOX_GATEWAY_SECRET 同值的共享密钥（也可用 TSB_GATEWAY_SECRET，或 Agent 按 "
                "secretRefs: [\"ADEP_GATEWAY_SECRET\"] 注入）"
            )
    else:
        hash_env = source_env.get("TSB_ADMIN_PASSWORD_HASH")
        hash_toml = auth_section.get("admin_password_hash")
        hash_raw = hash_env if (hash_env is not None and hash_env.strip() != "") else hash_toml
        plain_env = source_env.get("TSB_ADMIN_PASSWORD")
        plain_toml = auth_section.get("admin_password")
        plain_raw = plain_env if (plain_env is not None and plain_env != "") else plain_toml
        if isinstance(hash_raw, str) and hash_raw.strip() != "":
            admin_password_hash = hash_raw.strip()
            if not is_password_hash(admin_password_hash):
                raise ConfigError(
                    "admin_password_hash 格式非法：须为 pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>"
                )
        elif isinstance(plain_raw, str) and plain_raw != "":
            admin_password_hash = hash_password(plain_raw)
        else:
            raise ConfigError(
                "standalone 模式未配置管理员密码：请设置 TSB_ADMIN_PASSWORD（或 TSB_ADMIN_PASSWORD_HASH，"
                "或在 config.toml [auth] 配置 admin_password / admin_password_hash）；"
                "也可设置 ADEP_GATEWAY_SECRET 使用 adep 网关模式"
            )
        secret_raw = ""
        for name in ("TSB_SESSION_SECRET",):
            candidate = source_env.get(name)
            if candidate is not None and candidate.strip():
                secret_raw = candidate.strip()
                break
        if not secret_raw and isinstance(auth_section.get("session_secret"), str):
            secret_raw = str(auth_section.get("session_secret")).strip()
        session_secret = secret_raw or _load_or_create_session_secret(resolved_root / "config")
        if len(session_secret) < 16:
            raise ConfigError("TSB_SESSION_SECRET 过短（至少 16 个字符）")
        ttl_raw, ttl_source = _env_or_toml(
            source_env,
            "TSB_SESSION_TTL_HOURS",
            auth_section,
            "session_ttl_hours",
            DEFAULT_SESSION_TTL_HOURS,
        )
        session_ttl_sec = _parse_session_ttl_hours(ttl_raw, ttl_source) * 3600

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

    default_public_base = (
        DEFAULT_GATEWAY_PUBLIC_BASE_URL
        if auth_mode == AUTH_MODE_GATEWAY
        else DEFAULT_STANDALONE_PUBLIC_BASE_URL
    )
    public_raw: Any = publish_section.get("public_base_url", default_public_base)
    public_source = "config.toml"
    if "TSB_PUBLIC_BASE_URL" in source_env and source_env["TSB_PUBLIC_BASE_URL"].strip() != "":
        public_raw = source_env["TSB_PUBLIC_BASE_URL"].strip()
        public_source = "TSB_PUBLIC_BASE_URL"
    public_base_url = _parse_public_base_url(public_raw, public_source)

    static_raw = (source_env.get("TSB_STATIC_DIR") or "").strip()
    static_dir: Path | None = None
    if static_raw:
        static_dir = Path(static_raw).expanduser().resolve(strict=False)

    admin_raw, admin_source = _env_or_toml(
        source_env, "TSB_ADMIN_EMAILS", auth_section, "admin_emails", DEFAULT_ADMIN_EMAIL
    )
    admin_emails = _parse_admin_emails(admin_raw, admin_source)

    hub_raw, hub_source = _env_or_toml(
        source_env, "TSB_AUTH_HUB_URL", auth_section, "hub_url", ""
    )
    auth_hub_url = _parse_hub_url(hub_raw, hub_source)

    device_raw = config.get("device")
    device_section = device_raw if isinstance(device_raw, dict) else {}
    assets_raw, _assets_source = _env_or_toml(
        source_env, "TSB_DEVICE_ASSETS_DIR", device_section, "assets_dir", ""
    )
    device_assets_dir: Path | None = None
    if isinstance(assets_raw, str) and assets_raw.strip():
        device_assets_dir = Path(assets_raw.strip()).expanduser().resolve(strict=False)

    media_raw = config.get("media")
    media_section = media_raw if isinstance(media_raw, dict) else {}
    roots_raw, _roots_source = _env_or_toml(
        source_env, "TSB_MEDIA_ALBUM_ROOTS", media_section, "album_roots", DEFAULT_ALBUM_ROOTS
    )
    album_roots = _parse_album_roots(roots_raw)

    return Settings(
        data_root=resolved_root,
        gateway_secret=gateway_secret,
        gateway_max_skew_sec=max_skew,
        public_base_url=public_base_url,
        static_dir=static_dir,
        feishu_webhook=feishu_webhook,
        auth_mode=auth_mode,
        admin_password_hash=admin_password_hash,
        session_secret=session_secret,
        session_ttl_sec=session_ttl_sec,
        admin_emails=admin_emails,
        auth_hub_url=auth_hub_url,
        device_assets_dir=device_assets_dir,
        album_roots=album_roots,
    )