"""Hub 网关签名校验（S1）：`/api/*` 身份签名与 `X-Adep-Direct-Base` 短签名。

签名口径严格对齐 docs/05-api-design.md §「签名头规范（Hub → Service）」：
- 身份：hex(HMAC-SHA256(secret, METHOD + "\\n" + PATH + "\\n" + X-Adep-User-Id + "\\n" + X-Adep-Ts))
- 直连：hex(HMAC-SHA256(secret, "direct-base\\n" + X-Adep-Direct-Base + "\\n" + X-Adep-Direct-Ts))

PATH 为 origin-form 请求目标 `pathname + search`（含 query）；时间窗默认 ±60s（可配）。
密钥只从调用方传入的内存配置读取，不写日志、不落库。
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from dataclasses import dataclass
from typing import Mapping

from .errors import ApiError

HEADER_USER_ID = "X-Adep-User-Id"
HEADER_EMAIL = "X-Adep-Email"
HEADER_SERVICE = "X-Adep-Service"
HEADER_TS = "X-Adep-Ts"
HEADER_SIGNATURE = "X-Adep-Signature"

HEADER_DIRECT_BASE = "X-Adep-Direct-Base"
HEADER_DIRECT_TS = "X-Adep-Direct-Ts"
HEADER_DIRECT_SIGNATURE = "X-Adep-Direct-Signature"

_TS_PATTERN = re.compile(r"^\d{1,12}$")
_DIRECT_BASE_NETLOC_PATTERN = re.compile(r"^\[[0-9A-Fa-f:.]+\](?::\d{1,5})?$")


@dataclass(frozen=True)
class GatewayIdentity:
    user_id: str
    email: str
    service: str


def _header(headers: Mapping[str, str], name: str) -> str | None:
    value = headers.get(name)
    if value is not None:
        return value
    lowered = name.lower()
    for key, candidate in headers.items():
        if key.lower() == lowered:
            return candidate
    return None


def gateway_signature(
    secret: str, method: str, path_with_query: str, user_id: str, ts: str
) -> str:
    """计算 Hub 网关注入的 `X-Adep-Signature`（测试与辅助脚本复用同一口径）。"""
    message = f"{method.upper()}\n{path_with_query}\n{user_id}\n{ts}"
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def direct_base_signature(secret: str, base: str, ts: str) -> str:
    """计算 Hub 网关直连基地址短签名。"""
    message = f"direct-base\n{base}\n{ts}"
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def _parse_ts(raw: str) -> int | None:
    trimmed = raw.strip()
    if not _TS_PATTERN.match(trimmed):
        return None
    return int(trimmed)


def _skew_ok(ts: int, now: int, max_skew_sec: int) -> bool:
    return abs(now - ts) <= max_skew_sec


def verify_gateway_request(
    *,
    method: str,
    path_with_query: str,
    headers: Mapping[str, str],
    secret: str,
    max_skew_sec: int,
    now: int | None = None,
) -> GatewayIdentity:
    """校验 `/api/*` 的 Hub 网关身份签名；失败抛 `ApiError(401, ...)`。"""
    user_id = (_header(headers, HEADER_USER_ID) or "").strip()
    email = (_header(headers, HEADER_EMAIL) or "").strip()
    service = (_header(headers, HEADER_SERVICE) or "").strip()
    ts_raw = _header(headers, HEADER_TS)
    signature_raw = _header(headers, HEADER_SIGNATURE)
    if not user_id or not email or not service or ts_raw is None or signature_raw is None:
        raise ApiError(401, "TSB_AUTH_MISSING", "缺少 Hub 网关身份签名头（X-Adep-*）")
    ts = _parse_ts(ts_raw)
    if ts is None:
        raise ApiError(401, "TSB_AUTH_TIMESTAMP_INVALID", "X-Adep-Ts 非法（须为 Unix 秒）")
    current = int(time.time()) if now is None else now
    if not _skew_ok(ts, current, max_skew_sec):
        raise ApiError(401, "TSB_AUTH_TIMESTAMP_INVALID", "X-Adep-Ts 超出允许时间窗")
    expected = gateway_signature(secret, method, path_with_query, user_id, ts_raw.strip())
    provided = signature_raw.strip().lower()
    if not hmac.compare_digest(expected, provided):
        raise ApiError(401, "TSB_AUTH_BAD_SIGNATURE", "Hub 网关签名无效")
    return GatewayIdentity(user_id=user_id, email=email, service=service)


def normalize_direct_base(raw: str) -> str | None:
    """校验 `X-Adep-Direct-Base` 形态（`http(s)://[IPv6][:port]`，无路径/凭据）；非法返回 None。"""
    if raw == "" or raw != raw.strip() or len(raw) > 256 or any(ch.isspace() for ch in raw):
        return None
    if not (raw.startswith("http://") or raw.startswith("https://")):
        return None
    rest = raw.split("://", 1)[1]
    if rest.endswith("/"):
        rest = rest[:-1]
    if "/" in rest or "?" in rest or "#" in rest or "@" in rest:
        return None
    scheme = raw.split("://", 1)[0]
    if not _DIRECT_BASE_NETLOC_PATTERN.match(rest):
        return None
    host_part, _, port_part = rest.partition("]")
    host_hex = host_part.lstrip("[")
    if not host_hex or ":" not in host_hex or not re.fullmatch(r"[0-9A-Fa-f:.]+", host_hex):
        return None
    if port_part.startswith(":"):
        port = int(port_part[1:])
        if port < 1 or port > 65535:
            return None
    return f"{scheme}://{rest}"


def verify_direct_base(
    *,
    headers: Mapping[str, str],
    secret: str,
    max_skew_sec: int,
    now: int | None = None,
) -> str | None:
    """校验 `X-Adep-Direct-Base` 短签名；缺失/非法/过期返回 None（静默回退相对链接）。"""
    base = _header(headers, HEADER_DIRECT_BASE)
    ts_raw = _header(headers, HEADER_DIRECT_TS)
    signature_raw = _header(headers, HEADER_DIRECT_SIGNATURE)
    if base is None or ts_raw is None or signature_raw is None:
        return None
    normalized_base = normalize_direct_base(base)
    if normalized_base is None:
        return None
    ts = _parse_ts(ts_raw)
    if ts is None:
        return None
    current = int(time.time()) if now is None else now
    if not _skew_ok(ts, current, max_skew_sec):
        return None
    expected = direct_base_signature(secret, base, ts_raw.strip())
    provided = signature_raw.strip().lower()
    if not hmac.compare_digest(expected, provided):
        return None
    return normalized_base
