"""高风险接口限流（内存固定窗口，按 身份 + 动作 + 设备 维度）。

设计口径（docs/17 §E5，docs/05-api-design.md）：
- 仅作用于写/高风险动作：登录、dispatch/安装/危险动作/Token 重置/文件传输写/合集写；
  正常心跳、轮询、只读 GET 接口不经过本模块，不受影响。
- 超限返回 429 `TSB_RATE_LIMITED`；拒绝事件由既有审计中间件按 result=error 入账。
- 限制窗口为进程内存态：单实例部署口径；重启后窗口清空，不持久化、不共享。
- 多副本/多实例之间计数不汇总、不互通：每个进程各自维护一份固定窗口；水平扩容前如需全局
  统一口径，须改共享存储计数（Redis/DB），当前实现不提供该能力。
- 阈值为模块常量（见 `LIMITS`），如需调整改常量并同步 docs/05、docs/06。
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict

from .errors import ApiError

# 动作键 → (窗口内最大次数, 窗口秒数)
LIMITS: dict[str, tuple[int, int]] = {
    "auth.login": (20, 300),
    "device.dispatch": (30, 60),
    "device.install": (12, 60),
    "device.danger": (10, 60),
    "device.token_rotate": (5, 600),
    "device.transfer_write": (30, 60),
    "device.bundle_write": (10, 60),
}

_buckets: dict[str, list[float]] = defaultdict(list)
_lock = threading.Lock()


def _bucket_key(action: str, key: str, device_id: str) -> str:
    return f"{action}|{key}|{device_id}"


def enforce(action: str, key: str, device_id: str = "") -> None:
    """记录一次动作；超出窗口阈值抛 429 `TSB_RATE_LIMITED`。

    `key` 通常为身份邮箱/用户标识或客户端 IP；`device_id` 用于按设备隔离维度。
    未知动作键不设限（仅在白名单动作上显式调用本函数）。
    """
    if action not in LIMITS:
        return
    max_events, window_sec = LIMITS[action]
    bucket = _bucket_key(action, key, device_id)
    now = time.time()
    with _lock:
        events = [ts for ts in _buckets.get(bucket, []) if now - ts < window_sec]
        if len(events) >= max_events:
            raise ApiError(429, "TSB_RATE_LIMITED", "操作过于频繁，请稍后再试")
        events.append(now)
        _buckets[bucket] = events


def remaining(action: str, key: str, device_id: str = "") -> int:
    """查询窗口内剩余可调用次数（测试/诊断用，不参与业务）。"""
    if action not in LIMITS:
        return 0
    max_events, window_sec = LIMITS[action]
    bucket = _bucket_key(action, key, device_id)
    now = time.time()
    with _lock:
        events = [ts for ts in _buckets.get(bucket, []) if now - ts < window_sec]
        _buckets[bucket] = events
        return max(0, max_events - len(events))


def reset() -> None:
    """清空全部限流窗口（测试隔离用）。"""
    with _lock:
        _buckets.clear()
