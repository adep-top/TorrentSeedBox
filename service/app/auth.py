"""鉴权：Hub/adep 网关签名校验 + 独立部署会话 Cookie。

网关模式（`TSB_AUTH_MODE=gateway`，adep 平台部署时启用）：
- 身份：hex(HMAC-SHA256(secret, METHOD + "\\n" + PATH + "\\n" + X-Adep-User-Id + "\\n" + X-Adep-Ts))
- 直连：hex(HMAC-SHA256(secret, "direct-base\\n" + X-Adep-Direct-Base + "\\n" + X-Adep-Direct-Ts))
签名口径对齐 docs/05-api-design.md §「签名头规范（Hub → Service）」。

独立模式（`TSB_AUTH_MODE=standalone`，默认）：
- 管理员密码登录后下发 `tsb_session` HttpOnly Cookie，值 = base64url(payload) + "." + HMAC-SHA256；
- 密钥只从调用方传入的内存配置读取，不写日志、不落库。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass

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


# —— 独立部署（standalone）会话 Cookie ——

SESSION_COOKIE_NAME = "tsb_session"


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def create_session_token(
    secret: str,
    *,
    subject: str = "admin",
    ttl_sec: int,
    now: int | None = None,
) -> str:
    """生成签名会话令牌：`base64url(payload).hex(HMAC-SHA256(secret, base64url(payload)))`。"""
    issued = int(time.time()) if now is None else now
    payload = json.dumps(
        {"sub": subject, "iat": issued, "exp": issued + int(ttl_sec)},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    body = _b64url_encode(payload)
    signature = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def verify_session_token(
    token: str | None,
    secret: str,
    *,
    now: int | None = None,
) -> str | None:
    """校验会话令牌；有效返回 subject，无效/过期/签名不符返回 None。"""
    if not token or not secret or "." not in token:
        return None
    body, _, signature = token.partition(".")
    if not body or not signature:
        return None
    expected = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature.strip().lower()):
        return None
    try:
        payload = json.loads(_b64url_decode(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    subject = payload.get("sub")
    expires = payload.get("exp")
    if not isinstance(subject, str) or not subject:
        return None
    if not isinstance(expires, int):
        return None
    current = int(time.time()) if now is None else now
    if expires <= current:
        return None
    return subject


# —— 网关模式：调用 Hub 登出（退出登录 / 切换账号） ——

# Hub（better-auth）会话 Cookie 名：跨子域场景前缀为 adep-auth，旧版本为 better-auth。
# 只转发这些 Cookie 给 Hub 登出接口，不把其他 Cookie 带出本站。
HUB_SESSION_COOKIE_PREFIXES = (
    "__Secure-adep-auth.",
    "adep-auth.",
    "__Secure-better-auth.",
    "better-auth.",
)


class HubSignoutError(RuntimeError):
    """调用 Hub 登出接口失败（网络不可达 / 非 2xx / 响应非法）。"""


@dataclass(frozen=True)
class HubSignoutResult:
    """Hub 登出结果：需要回传给浏览器的删 Cookie 头，以及 IdP 侧登出地址（如有）。"""

    set_cookies: tuple[str, ...] = ()
    provider_logout_url: str | None = None


def hub_session_cookie_header(cookie_header: str | None) -> str:
    """从请求 Cookie 头中筛出 Hub 会话 Cookie，供服务端调用 Hub 登出接口时携带。"""
    if not cookie_header:
        return ""
    kept: list[str] = []
    for part in cookie_header.split(";"):
        item = part.strip()
        if not item or "=" not in item:
            continue
        name = item.split("=", 1)[0].strip()
        if name.startswith(HUB_SESSION_COOKIE_PREFIXES):
            kept.append(item)
    return "; ".join(kept)


def keep_hub_set_cookies(set_cookies: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """只回传 Hub 会话相关 Cookie 的 Set-Cookie（清 Cookie），屏蔽其他 Cookie。"""
    kept: list[str] = []
    for raw in set_cookies:
        if not isinstance(raw, str):
            continue
        pair = raw.split(";", 1)[0].strip()
        name = pair.split("=", 1)[0].strip()
        if name.startswith(HUB_SESSION_COOKIE_PREFIXES):
            kept.append(raw)
    return tuple(kept)


def request_hub_signout(
    hub_base_url: str,
    cookie_header: str,
    *,
    timeout_sec: float = 5.0,
) -> HubSignoutResult:
    """服务端调用 Hub 的 `POST /api/auth/sign-out` 结束 Hub 会话。

    - 以用户浏览器带来的 Hub 会话 Cookie 鉴权；`callbackURL` 固定 `/login`（须为 IdP 已登记的
      登出回跳地址），`disableRedirect=true` 让 Hub 以 JSON 返回 IdP 登出地址由前端整页跳转；
    - 返回的 Set-Cookie（清除 `.adep.top` 域会话 Cookie）原样回传给浏览器；
    - 网络失败 / 非 2xx / 响应非 JSON 抛 `HubSignoutError`，由调用方映射为 502。
    """
    base = hub_base_url.strip().rstrip("/")
    if not base:
        raise HubSignoutError("未配置 Hub 地址")
    if not cookie_header:
        return HubSignoutResult()
    payload = json.dumps({"callbackURL": "/login", "disableRedirect": True}).encode("utf-8")
    request = urllib.request.Request(
        f"{base}/api/auth/sign-out",
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": base,
            "Cookie": cookie_header,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_sec) as response:  # noqa: S310
            status = int(getattr(response, "status", 200))
            raw_body = response.read(65536)
            set_cookies = response.headers.get_all("Set-Cookie") or []
    except urllib.error.HTTPError as cause:
        raise HubSignoutError(f"Hub 登出接口返回 HTTP {cause.code}") from cause
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as cause:
        raise HubSignoutError(f"Hub 登出接口不可达：{cause}") from cause
    if status < 200 or status >= 300:
        raise HubSignoutError(f"Hub 登出接口返回 HTTP {status}")
    body: object = None
    try:
        body = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict):
        raise HubSignoutError("Hub 登出接口响应非法")
    provider_url = body.get("url")
    if not (isinstance(provider_url, str) and provider_url.startswith(("http://", "https://"))):
        provider_url = None
    return HubSignoutResult(
        set_cookies=keep_hub_set_cookies(set_cookies),
        provider_logout_url=provider_url,
    )
