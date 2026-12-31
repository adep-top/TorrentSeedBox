from __future__ import annotations

from typing import TypedDict

import pytest

from app.auth import (
    GatewayIdentity,
    direct_base_signature,
    gateway_signature,
    normalize_direct_base,
    verify_direct_base,
    verify_gateway_request,
)
from app.errors import ApiError
from tests.conftest import TEST_SECRET, direct_headers, sign_headers

NOW = 1_800_000_000


class _SignatureMismatch(TypedDict):
    """签名覆盖用例：改任一字段都应使验签失败（verify_gateway_request 的转发参数）。"""

    path_with_query: str
    method: str
    secret: str
    headers: dict[str, str]


def test_valid_gateway_signature_returns_identity() -> None:
    headers = sign_headers(method="POST", path="/api/tasks?limit=5", ts=NOW)
    identity = verify_gateway_request(
        method="post",
        path_with_query="/api/tasks?limit=5",
        headers=headers,
        secret=TEST_SECRET,
        max_skew_sec=60,
        now=NOW,
    )
    assert identity == GatewayIdentity(
        user_id="user-1", email="adep@foxmail.com", service="proj/torrentseedbox"
    )


@pytest.mark.parametrize(
    "missing",
    ["X-Adep-User-Id", "X-Adep-Email", "X-Adep-Service", "X-Adep-Ts", "X-Adep-Signature"],
)
def test_missing_gateway_header_is_401(missing: str) -> None:
    headers = sign_headers(ts=NOW)
    del headers[missing]
    with pytest.raises(ApiError) as caught:
        verify_gateway_request(
            method="GET",
            path_with_query="/api/me",
            headers=headers,
            secret=TEST_SECRET,
            max_skew_sec=60,
            now=NOW,
        )
    assert caught.value.status == 401
    assert caught.value.code == "TSB_AUTH_MISSING"


def test_bad_timestamp_window_and_signature_are_401() -> None:
    base = sign_headers(ts=NOW)
    cases = [
        ({**base, "X-Adep-Ts": str(NOW - 61)}, "TSB_AUTH_TIMESTAMP_INVALID"),
        ({**base, "X-Adep-Ts": str(NOW + 61)}, "TSB_AUTH_TIMESTAMP_INVALID"),
        ({**base, "X-Adep-Ts": "not-a-number"}, "TSB_AUTH_TIMESTAMP_INVALID"),
        ({**base, "X-Adep-Signature": "deadbeef"}, "TSB_AUTH_BAD_SIGNATURE"),
    ]
    for headers, code in cases:
        with pytest.raises(ApiError) as caught:
            verify_gateway_request(
                method="GET",
                path_with_query="/api/me",
                headers=headers,
                secret=TEST_SECRET,
                max_skew_sec=60,
                now=NOW,
            )
        assert (caught.value.status, caught.value.code) == (401, code)

    # 签名覆盖 query / 方法 / 密钥 / user id，任一变化都失败
    cases2: list[_SignatureMismatch] = [
        {"path_with_query": "/api/me?x=1", "method": "GET", "secret": TEST_SECRET, "headers": base},
        {"path_with_query": "/api/me", "method": "POST", "secret": TEST_SECRET, "headers": base},
        {"path_with_query": "/api/me", "method": "GET", "secret": "other-secret", "headers": base},
    ]
    for case in cases2:
        with pytest.raises(ApiError) as caught:
            verify_gateway_request(
                method=case["method"],
                path_with_query=case["path_with_query"],
                headers=case["headers"],
                secret=case["secret"],
                max_skew_sec=60,
                now=NOW,
            )
        assert caught.value.code == "TSB_AUTH_BAD_SIGNATURE"


def test_signature_case_and_header_case_insensitive() -> None:
    headers = {key.lower(): value for key, value in sign_headers(ts=NOW).items()}
    headers["x-adep-signature"] = headers["x-adep-signature"].upper()
    identity = verify_gateway_request(
        method="GET",
        path_with_query="/api/me",
        headers=headers,
        secret=TEST_SECRET,
        max_skew_sec=60,
        now=NOW,
    )
    assert identity.user_id == "user-1"
    assert gateway_signature(TEST_SECRET, "get", "/api/me", "user-1", str(NOW)) == gateway_signature(
        TEST_SECRET, "GET", "/api/me", "user-1", str(NOW)
    )


def test_direct_base_valid_and_failures_ignored() -> None:
    base = "http://[2001:db8:6ce9:8200::1]:18080"
    headers = direct_headers(base, ts=NOW)
    assert (
        verify_direct_base(headers=headers, secret=TEST_SECRET, max_skew_sec=60, now=NOW) == base
    )
    # 缺失 / 伪造 / 过期 / 非法 base 一律返回 None（静默回退）
    assert verify_direct_base(headers={}, secret=TEST_SECRET, max_skew_sec=60, now=NOW) is None
    assert (
        verify_direct_base(
            headers=direct_headers(base, ts=NOW, signature="00" * 32),
            secret=TEST_SECRET,
            max_skew_sec=60,
            now=NOW,
        )
        is None
    )
    assert (
        verify_direct_base(
            headers=direct_headers(base, ts=NOW - 120),
            secret=TEST_SECRET,
            max_skew_sec=60,
            now=NOW,
        )
        is None
    )
    bad_bases = [
        "http://[2001:db8::1]:18080/path",
        "http://[2001:db8::1]:18080?x=1",
        "http://user@[2001:db8::1]:18080",
        "http://example.com:18080",
        "ftp://[2001:db8::1]:18080",
        "http://[2001:db8::1]:99999",
        "http://[2001:db8::1]:18080 ",
    ]
    for bad in bad_bases:
        headers_bad = {
            "X-Adep-Direct-Base": bad,
            "X-Adep-Direct-Ts": str(NOW),
            "X-Adep-Direct-Signature": direct_base_signature(TEST_SECRET, bad, str(NOW)),
        }
        assert (
            verify_direct_base(
                headers=headers_bad, secret=TEST_SECRET, max_skew_sec=60, now=NOW
            )
            is None
        )


def test_normalize_direct_base() -> None:
    assert normalize_direct_base("http://[2001:db8::1]:18080") == "http://[2001:db8::1]:18080"
    assert normalize_direct_base("https://[2001:db8::1]:18080/") == "https://[2001:db8::1]:18080"
    assert normalize_direct_base("http://[2001:db8::1]") == "http://[2001:db8::1]"
    assert normalize_direct_base("http://[2001:db8::1]:0") is None
    assert normalize_direct_base("http://[2001:db8::1]:") is None
    assert normalize_direct_base("http://[]:18080") is None
    assert normalize_direct_base("") is None
