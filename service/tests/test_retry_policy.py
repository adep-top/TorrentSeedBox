"""D4 收口：重试策略分类器与动作白名单单测。

覆盖：可/不可重试错误报文分类、危险动作排除、动作白名单校验。
"""

from __future__ import annotations

import pytest

from app.retry_policy import (
    DEFAULT_RETRYABLE_ACTIONS,
    NON_RETRYABLE_ACTIONS,
    classify_failure,
    validate_retry_actions,
)


@pytest.mark.parametrize(
    "msg",
    [
        "download timeout",
        "curl: (28) timed out",
        "任务超时未完成",
        "device offline",
        "设备离线",
        "network unreachable",
        "connection reset by peer",
        "ECONNRESET",
        "ERR no response",
        "short 154613840/427721476",
        "PUSH dl=59770544 59770544 install rc=-6 nsp read @58728196",
        # D27 实测：206 分段续传中途断流 / 网关瞬时状态码
        "http 206 rc=56",
        "http 503 rc=7",
        "http 200 rc=28",
        "http 429 rc=56",
        "http 502 rc=18",
    ],
)
def test_retryable_transient_failures(msg: str) -> None:
    ok, reason = classify_failure(1, msg)
    assert ok is True, reason
    assert reason == ""


@pytest.mark.parametrize(
    "msg",
    [
        "install rc=-5 nomem",
        "out of memory",
        "内存不足",
        "ticket expired",
        "下载票据失效",
        "permission denied",
        "权限不足",
        "invalid title_id",
        "参数错误",
        "game not found",
        "already installed",
    ],
)
def test_non_retryable_deterministic_failures(msg: str) -> None:
    ok, reason = classify_failure(1, msg)
    assert ok is False
    assert reason == "non_retryable_error"


@pytest.mark.parametrize("msg", ["", "未知错误", "weird rc=2"])
def test_unknown_failure_fails_closed(msg: str) -> None:
    ok, reason = classify_failure(1, msg)
    assert ok is False
    assert reason == "unknown_error"


def test_zero_code_is_not_failed() -> None:
    ok, reason = classify_failure(0, "timeout")
    assert ok is False
    assert reason == "not_failed"


def test_dangerous_actions_excluded_from_default_retry() -> None:
    for action in NON_RETRYABLE_ACTIONS:
        assert action not in DEFAULT_RETRYABLE_ACTIONS
    # 危险动作至少覆盖需求点名的几类
    for action in ("reboot", "shutdown", "app_uninstall", "fs_delete", "install"):
        assert action in NON_RETRYABLE_ACTIONS


def test_validate_retry_actions_accepts_safe_actions() -> None:
    cleaned = validate_retry_actions(["screenshot", "app_list", "screenshot", ""])
    assert cleaned == ["screenshot", "app_list"]


@pytest.mark.parametrize(
    "action",
    ["install", "reboot", "shutdown", "app_uninstall", "fs_delete", "fs_move", "app_exit"],
)
def test_validate_retry_actions_rejects_dangerous(action: str) -> None:
    with pytest.raises(ValueError, match="禁止自动重试"):
        validate_retry_actions([action])


def test_validate_retry_actions_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="未知动作"):
        validate_retry_actions(["format_card"])
