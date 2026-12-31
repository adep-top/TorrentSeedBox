from __future__ import annotations

import io
import urllib.parse

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.media import (
    MediaError,
    MediaProxy,
    UpstreamError,
    _validate_image_url,
    build_candidate_urls,
    normalize_image_url,
    process_image,
)
from tests.conftest import app_for, sign_headers

RAW_URL = "https://raw.githubusercontent.com/Langegen/switch-game-collection/main/covers/6953089.jpg"


def _png_bytes(width: int = 640, height: int = 480, color=(200, 30, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def test_url_validation_and_mirror_candidates() -> None:
    with pytest.raises(MediaError) as exc:
        _validate_image_url("https://evil.example.com/a.jpg")
    assert exc.value.status_code == 403
    with pytest.raises(MediaError):
        _validate_image_url("http://127.0.0.1/a.jpg")
    with pytest.raises(MediaError):
        _validate_image_url("https://raw.githubusercontent.com:8443/a.jpg")
    with pytest.raises(MediaError):
        _validate_image_url("https://user:pass@raw.githubusercontent.com/a.jpg")
    assert normalize_image_url("HTTPS://Raw.GitHubUserContent.com/a/b.jpg") == (
        "https://raw.githubusercontent.com/a/b.jpg"
    )
    candidates = build_candidate_urls(normalize_image_url(RAW_URL))
    assert candidates[0].startswith("https://fastly.jsdelivr.net/gh/Langegen/switch-game-collection@main/covers/")
    assert any(url.startswith("https://cdn.jsdelivr.net/gh/") for url in candidates)
    assert candidates[-1] == RAW_URL
    preferred = build_candidate_urls(normalize_image_url(RAW_URL), preferred=RAW_URL)
    assert preferred[0] == RAW_URL


def test_process_image_resizes_and_rejects_invalid() -> None:
    body, width, height = process_image(_png_bytes(640, 480), 320)
    assert width == 320
    assert height == 240
    with Image.open(io.BytesIO(body)) as image:
        assert image.format == "WEBP"
        assert image.size == (320, 240)
    # 原图小于目标宽度时不放大
    body, width, height = process_image(_png_bytes(100, 80), 320)
    assert (width, height) == (100, 80)
    with pytest.raises(ValueError):
        process_image(b"not an image", 320)
    with pytest.raises(ValueError):
        process_image(_png_bytes(8200, 2), 320)


def test_proxy_cache_mirror_fallback_cooldown_and_negative_cache(settings: Settings) -> None:
    calls: list[str] = []
    raw_bytes = _png_bytes(640, 480)

    def fetcher(url: str, timeout: float):
        calls.append(url)
        if "fastly.jsdelivr.net" in url:
            raise UpstreamError(503, "fastly down")
        if "cdn.jsdelivr.net" in url:
            raise UpstreamError(503, "cdn down")
        return raw_bytes, "image/png"

    proxy = MediaProxy(settings, fetcher=fetcher)
    result = proxy.get_image(RAW_URL, 300)
    assert result.status == 200
    assert result.media_type == "image/webp"
    assert result.width == 300
    assert len(calls) == 3
    # 成功的原始镜像会在会话内优先
    assert calls[-1] == RAW_URL
    assert proxy._preferred[normalize_image_url(RAW_URL)] == RAW_URL

    # 缓存命中 + 304
    calls.clear()
    cached = proxy.get_image(RAW_URL, 300)
    assert cached.status == 200
    assert calls == []
    not_modified = proxy.get_image(RAW_URL, 300, if_none_match=cached.etag)
    assert not_modified.status == 304
    assert not_modified.body is None

    # 新宽度：使用会话内记住的镜像顺序，原始镜像排第一
    result2 = proxy.get_image(RAW_URL, 200)
    assert result2.status == 200
    assert calls[0] == RAW_URL

    # 并发失败合并：同一冷却波次不累加 failures
    proxy.host_cooldown_sec = 300
    proxy._now = lambda: 1000.0
    with proxy._lock:
        proxy._hosts.clear()
    proxy._record_host_failure("fastly.jsdelivr.net", 503)
    proxy._record_host_failure("fastly.jsdelivr.net", 503)
    proxy._record_host_failure("fastly.jsdelivr.net", 503)
    state = proxy._hosts["fastly.jsdelivr.net"]
    assert state.failures == 1
    assert state.cooldown_until == 1300.0
    assert proxy._host_available("fastly.jsdelivr.net") is False
    proxy._record_host_failure("fastly.jsdelivr.net", 404)
    assert proxy._hosts["fastly.jsdelivr.net"].failures == 1

    # 404 负缓存：不重复打上游，也不惩罚主机
    missing_calls: list[str] = []

    def missing_fetcher(url: str, timeout: float):
        missing_calls.append(url)
        raise UpstreamError(404, "not found")

    missing_proxy = MediaProxy(settings, fetcher=missing_fetcher)
    missing_url = "https://i128.fastpic.org/big/2024/0101/aa/bbbb.jpg"
    with pytest.raises(MediaError) as first:
        missing_proxy.get_image(missing_url, 300)
    assert first.value.status_code == 404
    first_count = len(missing_calls)
    assert first_count == 1
    with pytest.raises(MediaError):
        missing_proxy.get_image(missing_url, 300)
    assert len(missing_calls) == first_count
    assert missing_proxy._hosts == {}


def test_media_health_only_reports_sustained_host_degradation(settings: Settings) -> None:
    proxy = MediaProxy(settings, fetcher=lambda url, timeout: (_png_bytes(), "image/png"))
    clock = {"now": 1000.0}
    proxy._now = lambda: clock["now"]
    proxy.host_cooldown_sec = 300
    proxy.host_alert_grace_sec = 120
    proxy.host_alert_hold_sec = 600

    proxy._record_host_failure("fastly.jsdelivr.net", 503)
    health = proxy.health()
    assert health["degraded_hosts"] == ["fastly.jsdelivr.net"]
    assert health["sustained_degraded_hosts"] == []

    # 超过宽限期仍在失败 → 上报为持续降级
    clock["now"] = 1120.0
    assert proxy.health()["sustained_degraded_hosts"] == ["fastly.jsdelivr.net"]

    # 冷却到期但最后一次失败仍在保持窗口内 → 桥接冷却间隙，不误报恢复
    clock["now"] = 1400.0
    health = proxy.health()
    assert health["degraded_hosts"] == []
    assert health["sustained_degraded_hosts"] == ["fastly.jsdelivr.net"]

    # 超过保持窗口且期间无新失败 → 视为恢复
    clock["now"] = 1601.0
    assert proxy.health()["sustained_degraded_hosts"] == []

    # 再次失败会延续同一失败周期并刷新保持窗口
    proxy._record_host_failure("fastly.jsdelivr.net", 503)
    assert proxy.health()["sustained_degraded_hosts"] == ["fastly.jsdelivr.net"]

    # 成功抓取后立即清除失败记录
    proxy._record_host_success("fastly.jsdelivr.net")
    health = proxy.health()
    assert health["degraded_hosts"] == []
    assert health["sustained_degraded_hosts"] == []


def test_media_endpoint_signed_and_error_cases(client: TestClient, settings: Settings) -> None:
    raw_bytes = _png_bytes(500, 500)

    def fake_fetch(url: str, timeout: float):
        return raw_bytes, "image/png"

    app = app_for(client)
    app.state.media.fetcher = fake_fetch
    encoded = urllib.parse.quote(RAW_URL, safe="")
    path = f"/api/media/image?u={encoded}&w=240"
    response = client.get(path, headers=sign_headers(path=path))
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("image/webp")
    assert response.headers["cache-control"].startswith("private")
    etag = response.headers["etag"]
    assert etag

    not_modified = client.get(
        path,
        headers={**sign_headers(path=path), "If-None-Match": etag},
    )
    assert not_modified.status_code == 304
    assert not_modified.content == b""

    blocked_url = "https://evil.example.com/x.jpg"
    blocked_path = f"/api/media/image?u={urllib.parse.quote(blocked_url, safe='')}&w=240"
    blocked = client.get(blocked_path, headers=sign_headers(path=blocked_path))
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "TSB_MEDIA_HOST_BLOCKED"

    # 访客公开目录需要加载封面/截图：匿名 GET 免登录放行
    guest = client.get(path)
    assert guest.status_code == 200, guest.text
    assert guest.headers["content-type"].startswith("image/webp")
