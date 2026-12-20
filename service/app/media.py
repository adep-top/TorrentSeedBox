"""受控图片代理：封面/截图镜像回退、磁盘缓存、尺寸压缩、失败冷却。

设计参考 TorrentShopNX v2.32 的封面/截图加载加固：
- 只代理白名单图片域名，禁止内网/任意 URL（防 SSRF）；
- raw.githubusercontent.com 自动优先走 jsDelivr 镜像，成功镜像在会话内保持优先；
- 上游响应字节数、图片尺寸与像素数都有硬上限，统一转为 WebP 缩略图；
- 400/404/410 进入负缓存；403/502/504 触发主机冷却，并合并同一波次的并发失败；
- 相同图片并发请求合并为一次上游抓取；磁盘缓存按 LRU 清理。
"""

from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageOps

from .config import Settings

MAX_MEDIA_BYTES = 12 * 1024 * 1024
MAX_IMAGE_DIMENSION = 8192
MAX_IMAGE_PIXELS = 20_000_000
MAX_WIDTH = 1920
DEFAULT_WIDTH = 360
CACHE_TTL_SEC = 30 * 24 * 3600
NEGATIVE_TTL_SEC = 600
HOST_COOLDOWN_SEC = 300
TRANSIENT_COOLDOWN_SEC = 60
# 图片镜像告警去抖：连续失败持续达到宽限期才对外报告降级；
# 最后一次失败后在保持窗口内仍视为降级，避免冷却间隙造成告警反复触发/恢复。
HOST_ALERT_GRACE_SEC = 120
HOST_ALERT_HOLD_SEC = 600
FETCH_TIMEOUT_SEC = 12.0
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP"}
ALLOWED_IMAGE_SUFFIXES = (
    "wsrv.nl",
    "githubusercontent.com",
    "github.com",
    "jsdelivr.net",
    "fastpic.org",
    "imageban.ru",
    "vfl.ru",
    "radikal.ru",
    "imagebam.com",
    "alicdn.com",
    "gitlab.com",
    "gitverse.ru",
    "ibb.co",
    "imgbb.com",
    "forthereusers.org",
    "tinfoil.io",
)
# 兼容 Pillow 的炸弹保护阈值；具体像素/尺寸检查在 process_image 中完成
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS


class MediaError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class UpstreamError(Exception):
    def __init__(self, status_code: int, message: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message or f"HTTP {status_code}"


@dataclass(frozen=True)
class MediaResult:
    status: int
    body: bytes | None
    media_type: str
    etag: str
    width: int
    height: int


@dataclass
class _HostState:
    failures: int = 0
    cooldown_until: float = 0.0
    last_error: str = ""
    failing_since: float = 0.0
    last_failure_at: float = 0.0


def _validate_image_url(raw_url: str) -> urllib.parse.SplitResult:
    if not isinstance(raw_url, str):
        raise MediaError(400, "TSB_MEDIA_INVALID_URL", "图片地址非法")
    url = raw_url.strip()
    if not url or len(url) > 2048 or any(ord(ch) < 32 for ch in url):
        raise MediaError(400, "TSB_MEDIA_INVALID_URL", "图片地址非法")
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError as cause:
        raise MediaError(400, "TSB_MEDIA_INVALID_URL", "图片地址非法") from cause
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise MediaError(400, "TSB_MEDIA_INVALID_URL", "图片地址须为 http(s) URL")
    if parsed.username or parsed.password:
        raise MediaError(400, "TSB_MEDIA_INVALID_URL", "图片地址不允许携带凭据")
    try:
        port = parsed.port
    except ValueError as cause:
        raise MediaError(400, "TSB_MEDIA_INVALID_URL", "图片地址端口非法") from cause
    if port not in (None, 80, 443):
        raise MediaError(400, "TSB_MEDIA_INVALID_URL", "图片地址端口不允许")
    host = parsed.hostname.rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
        raise MediaError(403, "TSB_MEDIA_HOST_BLOCKED", "不支持直接代理 IP 地址")
    except ValueError:
        pass
    if not any(host == suffix or host.endswith("." + suffix) for suffix in ALLOWED_IMAGE_SUFFIXES):
        raise MediaError(403, "TSB_MEDIA_HOST_BLOCKED", "图片域名不在允许列表内")
    return parsed


def normalize_image_url(raw_url: str) -> str:
    parsed = _validate_image_url(raw_url)
    host = (parsed.hostname or "").rstrip(".").lower()
    path = parsed.path or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    scheme = parsed.scheme.lower()
    default_port = (scheme == "http" and parsed.port == 80) or (
        scheme == "https" and parsed.port == 443
    )
    port = "" if parsed.port is None or default_port else f":{parsed.port}"
    return f"{scheme}://{host}{port}{path}{query}"


def build_candidate_urls(normalized_url: str, preferred: str | None = None) -> list[str]:
    """构造镜像候选顺序：raw.githubusercontent.com 优先走 jsDelivr，其次原始地址。"""
    parsed = urllib.parse.urlsplit(normalized_url)
    host = (parsed.hostname or "").lower()
    candidates: list[str] = []
    if host == "raw.githubusercontent.com":
        segments = [urllib.parse.unquote(segment) for segment in parsed.path.split("/") if segment]
        if len(segments) >= 4:
            owner, repo, branch, *rest = segments
            if branch == "refs" and len(segments) >= 6 and segments[3] in ("heads", "tags"):
                branch = segments[4]
                rest = segments[5:]
            if owner and repo and branch and rest:
                encoded_branch = urllib.parse.quote(branch, safe="")
                encoded_path = urllib.parse.quote("/".join(rest), safe="/")
                for mirror in ("fastly.jsdelivr.net", "cdn.jsdelivr.net"):
                    candidates.append(
                        f"https://{mirror}/gh/{owner}/{repo}@{encoded_branch}/{encoded_path}"
                    )
    candidates.append(normalized_url)
    # 去重并保持顺序
    unique: list[str] = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    if preferred and preferred in unique:
        unique.remove(preferred)
        unique.insert(0, preferred)
    return unique


def process_image(raw: bytes, width: int) -> tuple[bytes, int, int]:
    """校验并压缩图片为 WebP；超过安全上限或非栅格图片直接拒绝。"""
    if not raw or len(raw) > MAX_MEDIA_BYTES:
        raise ValueError("图片体积超过上限")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in ALLOWED_FORMATS:
                raise ValueError("不支持的图片格式")
            source_width, source_height = image.size
            if (
                source_width <= 0
                or source_height <= 0
                or source_width > MAX_IMAGE_DIMENSION
                or source_height > MAX_IMAGE_DIMENSION
                or source_width * source_height > MAX_IMAGE_PIXELS
            ):
                raise ValueError("图片尺寸超过上限")
            if getattr(image, "is_animated", False):
                image.seek(0)
            image = ImageOps.exif_transpose(image)
            has_alpha = image.mode in ("RGBA", "LA") or (
                image.mode == "P" and "transparency" in image.info
            )
            converted = image.convert("RGBA" if has_alpha else "RGB")
            if converted.width > width:
                target_height = max(1, round(converted.height * width / converted.width))
                converted = converted.resize((width, target_height), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            converted.save(buffer, format="WEBP", quality=82, method=4)
            return buffer.getvalue(), converted.width, converted.height
    except MediaError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as cause:
        raise ValueError("图片像素数超过上限") from cause
    except ValueError:
        raise
    except Exception as cause:  # Pillow 解码错误
        raise ValueError(f"图片解码失败：{cause}") from cause


class _AllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        try:
            _validate_image_url(newurl)
        except MediaError as cause:
            raise urllib.error.HTTPError(newurl, 403, str(cause), headers, fp) from cause
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http_fetch(url: str, timeout: float = FETCH_TIMEOUT_SEC) -> tuple[bytes, str]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; TorrentSeedBox/1.0)",
            "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8,*/*;q=0.2",
            "Accept-Encoding": "identity",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(_AllowlistRedirectHandler())
    try:
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise UpstreamError(int(status), f"HTTP {status}")
            content_type = str(response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if content_type and not (
                content_type.startswith("image/") or content_type == "application/octet-stream"
            ):
                raise UpstreamError(415, "上游返回的不是图片")
            body = response.read(MAX_MEDIA_BYTES + 1)
            if len(body) > MAX_MEDIA_BYTES:
                raise UpstreamError(413, "图片体积超过上限")
            return body, content_type or "application/octet-stream"
    except urllib.error.HTTPError as exc:
        raise UpstreamError(int(exc.code), str(exc.reason or exc)) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpstreamError(0, str(getattr(exc, "reason", exc))) from exc


class MediaProxy:
    def __init__(
        self,
        settings: Settings,
        *,
        fetcher: Callable[[str, float], tuple[bytes, str]] | None = None,
        max_cache_bytes: int | None = None,
    ) -> None:
        self.settings = settings
        self.cache_dir = settings.cache_dir / "media"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.fetcher = fetcher or _http_fetch
        if max_cache_bytes is None:
            raw_mb = os.environ.get("TSB_MEDIA_CACHE_MB", "512").strip()
            try:
                cache_mb = max(16, min(4096, int(raw_mb)))
            except ValueError:
                cache_mb = 512
            max_cache_bytes = cache_mb * 1024 * 1024
        self.max_cache_bytes = max_cache_bytes
        self.host_cooldown_sec = HOST_COOLDOWN_SEC
        self.host_alert_grace_sec = HOST_ALERT_GRACE_SEC
        self.host_alert_hold_sec = HOST_ALERT_HOLD_SEC
        self._now = time.monotonic
        self._lock = threading.RLock()
        self._hosts: dict[str, _HostState] = {}
        self._negative: dict[str, tuple[float, int, str]] = {}
        self._preferred: dict[str, str] = {}
        self._inflight: dict[str, threading.Event] = {}
        # 限制同时解码的图片数量，避免多张大图并发解码在 1 GiB 容器内抬高峰值内存
        self._process_slots = threading.Semaphore(2)
        self._writes_since_prune = 0
        self._stats = {"requests": 0, "cache_hits": 0, "fetched": 0, "failed": 0, "mirror_fallbacks": 0}

    def health(self) -> dict[str, Any]:
        """镜像健康快照：主机冷却状态、负缓存与请求计数（供告警/状态面板使用）。"""
        now = self._now()
        with self._lock:
            hosts = []
            for host, state in sorted(self._hosts.items()):
                remaining = max(0, int(state.cooldown_until - now))
                failing_for = (
                    max(0, int(now - state.failing_since)) if state.failing_since > 0 else 0
                )
                sustained = (
                    state.failing_since > 0
                    and failing_for >= self.host_alert_grace_sec
                    and now - state.last_failure_at <= self.host_alert_hold_sec
                )
                hosts.append(
                    {
                        "host": host,
                        "failures": state.failures,
                        "last_error": state.last_error,
                        "cooldown_remaining": remaining,
                        "failing_for": failing_for,
                        "degraded": remaining > 0,
                        "sustained_degraded": sustained,
                    }
                )
            try:
                cache_files = [item for item in self.cache_dir.iterdir() if item.is_file() and not item.name.startswith(".")]
                cache_bytes = sum(item.stat().st_size for item in cache_files)
                cache_entries = len([item for item in cache_files if item.name.endswith(".webp")])
            except OSError:
                cache_bytes = 0
                cache_entries = 0
            return {
                "configured": True,
                "cache_entries": cache_entries,
                "cache_bytes": cache_bytes,
                "cache_limit_bytes": self.max_cache_bytes,
                "stats": dict(self._stats),
                "hosts": hosts,
                "degraded_hosts": [item["host"] for item in hosts if item["degraded"]],
                "sustained_degraded_hosts": [
                    item["host"] for item in hosts if item["sustained_degraded"]
                ],
                "negative_entries": len(self._negative),
            }

    @staticmethod
    def _clamp_width(width: Any) -> int:
        try:
            parsed = int(width)
        except (TypeError, ValueError):
            parsed = DEFAULT_WIDTH
        if parsed <= 0:
            parsed = DEFAULT_WIDTH
        return max(1, min(MAX_WIDTH, parsed))

    @staticmethod
    def _cache_key(url: str, width: int) -> str:
        return hashlib.sha256(f"{url}\n{width}".encode("utf-8")).hexdigest()

    def _cache_paths(self, key: str) -> tuple[Path, Path]:
        return self.cache_dir / f"{key}.webp", self.cache_dir / f"{key}.json"

    def _read_cache(self, key: str, if_none_match: str | None) -> MediaResult | None:
        body_path, meta_path = self._cache_paths(key)
        try:
            if not body_path.is_file() or not meta_path.is_file():
                return None
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            cached_at = float(meta.get("cached_at") or 0)
            if cached_at <= 0 or time.time() - cached_at > CACHE_TTL_SEC:
                return None
            etag = str(meta.get("etag") or "")
            width = int(meta.get("width") or 0)
            height = int(meta.get("height") or 0)
            if not etag:
                return None
            if if_none_match and if_none_match.strip() == etag:
                return MediaResult(304, None, "image/webp", etag, width, height)
            body = body_path.read_bytes()
            if not body:
                return None
            return MediaResult(200, body, "image/webp", etag, width, height)
        except (OSError, ValueError, json.JSONDecodeError):
            return None

    def _store_cache(self, key: str, body: bytes, width: int, height: int) -> str:
        body_path, meta_path = self._cache_paths(key)
        etag = '"' + hashlib.sha256(f"{key}:{time.time_ns()}".encode()).hexdigest()[:24] + '"'
        suffix = f".tmp-{threading.get_ident()}"
        body_tmp = body_path.with_name(body_path.name + suffix)
        meta_tmp = meta_path.with_name(meta_path.name + suffix)
        try:
            body_tmp.write_bytes(body)
            meta_tmp.write_text(
                json.dumps(
                    {"etag": etag, "width": width, "height": height, "cached_at": time.time()},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            os.replace(body_tmp, body_path)
            os.replace(meta_tmp, meta_path)
        finally:
            for temp in (body_tmp, meta_tmp):
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
        self._writes_since_prune += 1
        if self._writes_since_prune >= 20:
            self._writes_since_prune = 0
            self._prune_cache()
        return etag

    def _prune_cache(self) -> None:
        try:
            entries: list[tuple[float, Path]] = []
            total = 0
            for path in self.cache_dir.iterdir():
                if not path.is_file() or path.name.startswith("."):
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    continue
                total += stat.st_size
                entries.append((stat.st_mtime, path))
            if total <= self.max_cache_bytes:
                return
            entries.sort(key=lambda item: item[0])
            target = int(self.max_cache_bytes * 0.8)
            for _mtime, path in entries:
                if total <= target:
                    break
                try:
                    size = path.stat().st_size
                    path.unlink(missing_ok=True)
                    total -= size
                except OSError:
                    continue
        except OSError:
            return

    def _host_available(self, host: str) -> bool:
        with self._lock:
            state = self._hosts.get(host)
            return state is None or state.cooldown_until <= self._now()

    def _record_host_failure(self, host: str, status_code: int) -> None:
        now = self._now()
        with self._lock:
            state = self._hosts.setdefault(host, _HostState())
            if state.failing_since <= 0:
                state.failing_since = now
            state.last_failure_at = now
            # 同一波次并发失败合并：冷却期内不继续累加，避免一次抖动直接升级
            if state.cooldown_until > now and state.failures > 0:
                return
            if status_code in (403, 429, 502, 503, 504):
                state.failures += 1
                state.last_error = f"HTTP {status_code}"
                if status_code == 429:
                    state.cooldown_until = now + min(TRANSIENT_COOLDOWN_SEC, self.host_cooldown_sec)
                else:
                    state.cooldown_until = now + self.host_cooldown_sec
            else:
                state.failures += 1
                state.last_error = f"HTTP {status_code}" if status_code else "network error"
                if state.failures >= 2:
                    state.cooldown_until = now + TRANSIENT_COOLDOWN_SEC

    def _record_host_success(self, host: str) -> None:
        with self._lock:
            self._hosts.pop(host, None)

    def _negative_hit(self, normalized_url: str) -> MediaError | None:
        now = self._now()
        with self._lock:
            entry = self._negative.get(normalized_url)
            if entry is None:
                return None
            expires, status, message = entry
            if expires <= now:
                self._negative.pop(normalized_url, None)
                return None
            return MediaError(status, "TSB_MEDIA_UNAVAILABLE", message)

    def _set_negative(self, normalized_url: str, status: int, message: str) -> None:
        with self._lock:
            self._negative[normalized_url] = (self._now() + NEGATIVE_TTL_SEC, status, message)

    def get_image(
        self,
        raw_url: str,
        width: Any = DEFAULT_WIDTH,
        if_none_match: str | None = None,
    ) -> MediaResult:
        normalized_url = normalize_image_url(raw_url)
        clamped_width = self._clamp_width(width)
        key = self._cache_key(normalized_url, clamped_width)
        with self._lock:
            self._stats["requests"] += 1
        cached = self._read_cache(key, if_none_match)
        if cached is not None:
            with self._lock:
                self._stats["cache_hits"] += 1
            return cached
        negative = self._negative_hit(normalized_url)
        if negative is not None:
            raise negative

        while True:
            with self._lock:
                event = self._inflight.get(key)
                if event is None:
                    event = threading.Event()
                    self._inflight[key] = event
                    owner = True
                    break
                owner = False
            if not event.wait(timeout=FETCH_TIMEOUT_SEC + 3):
                raise MediaError(504, "TSB_MEDIA_TIMEOUT", "等待图片抓取超时")
            cached = self._read_cache(key, if_none_match)
            if cached is not None:
                return cached
            negative = self._negative_hit(normalized_url)
            if negative is not None:
                raise negative
            # 其他请求失败后释放，重新竞争一次（最多重新尝试一次）
            with self._lock:
                if key not in self._inflight:
                    continue
            raise MediaError(502, "TSB_MEDIA_FETCH_FAILED", "图片抓取失败")

        try:
            return self._fetch_and_cache(normalized_url, clamped_width, key)
        finally:
            with self._lock:
                self._inflight.pop(key, None)
                event.set()

    def _fetch_and_cache(self, normalized_url: str, width: int, key: str) -> MediaResult:
        with self._lock:
            preferred = self._preferred.get(normalized_url)
        candidates = build_candidate_urls(normalized_url, preferred)
        permanent: tuple[int, str] | None = None
        transient_status = 0
        transient_message = "图片抓取失败"
        for candidate in candidates:
            parsed = urllib.parse.urlsplit(candidate)
            host = (parsed.hostname or "").lower()
            if not self._host_available(host):
                transient_status = 503
                transient_message = "图片镜像暂时冷却中"
                continue
            try:
                raw, _content_type = self.fetcher(candidate, FETCH_TIMEOUT_SEC)
            except UpstreamError as exc:
                status = int(exc.status_code)
                if status in (400, 404, 410):
                    # 单个资源缺失不惩罚主机，仅作为该 URL 的永久失败
                    permanent = (status, "图片不存在")
                    continue
                self._record_host_failure(host, status)
                transient_status = status if status in (403, 429, 502, 503, 504) else 502
                transient_message = exc.message or "图片抓取失败"
                continue
            try:
                with self._process_slots:
                    body, out_width, out_height = process_image(raw, width)
            except ValueError as exc:
                permanent = (422, str(exc))
                continue
            etag = self._store_cache(key, body, out_width, out_height)
            self._record_host_success(host)
            with self._lock:
                self._preferred[normalized_url] = candidate
                self._negative.pop(normalized_url, None)
                self._stats["fetched"] += 1
                if candidates and candidate != candidates[0]:
                    self._stats["mirror_fallbacks"] += 1
            return MediaResult(200, body, "image/webp", etag, out_width, out_height)

        with self._lock:
            self._stats["failed"] += 1
        if permanent is not None and transient_status == 0:
            status, message = permanent
            # 404/410 对外统一 404；被拒绝的格式/过大图片用 422
            public_status = 404 if status in (400, 404, 410) else 422
            self._set_negative(normalized_url, public_status, message)
            raise MediaError(public_status, "TSB_MEDIA_UNAVAILABLE", message)
        if transient_status:
            raise MediaError(
                503 if transient_status in (429, 503) else 502,
                "TSB_MEDIA_FETCH_FAILED",
                transient_message,
            )
        raise MediaError(502, "TSB_MEDIA_FETCH_FAILED", "图片抓取失败")
