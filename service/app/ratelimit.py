"""高风险接口限流（共享 SQLite 计数；未配置时进程内存兜底）。

设计口径（docs/17 §E5，docs/05-api-design.md）：
- 仅作用于写/高风险动作：登录、dispatch/安装/危险动作/Token 重置/文件传输写/合集写；
  正常心跳、轮询、只读 GET 接口不经过本模块，不受影响。
- 超限返回 429 `TSB_RATE_LIMITED`；拒绝事件由既有审计中间件按 result=error 入账。
- 共享口径（生产）：计数落在同一 Volume `app.db` 的 `rate_limit_events` 表（迁移 028），
  多进程/多实例共享同一窗口；清理过期、计数、插入在 `BEGIN IMMEDIATE` 事务内原子完成，
  避免并发竞态；连接开 WAL + `busy_timeout`，跨线程访问由模块锁串行化。
- 降级兜底（单测/未 configure）：进程内存固定窗口，重启后清空，不持久化、不共享。
- 阈值为模块常量（见 `LIMITS`），如需调整改常量并同步 docs/05、docs/06。
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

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


def _bucket_key(action: str, key: str, device_id: str) -> str:
    return f"{action}|{key}|{device_id}"


class _MemoryStore:
    """进程内存固定窗口兜底（单测隔离/未 configure 降级）。"""

    def __init__(self) -> None:
        self.buckets: dict[str, list[float]] = defaultdict(list)
        self._lock = threading.Lock()

    def close(self) -> None:
        """兼容 DbStore 生命周期接口；内存态为空操作。"""

    def enforce(self, bucket: str, now: float, max_events: int, window_sec: int) -> None:
        with self._lock:
            events = [ts for ts in self.buckets.get(bucket, []) if now - ts < window_sec]
            if len(events) >= max_events:
                raise ApiError(429, "TSB_RATE_LIMITED", "操作过于频繁，请稍后再试")
            events.append(now)
            self.buckets[bucket] = events

    def remaining(self, bucket: str, now: float, max_events: int, window_sec: int) -> int:
        with self._lock:
            events = [ts for ts in self.buckets.get(bucket, []) if now - ts < window_sec]
            self.buckets[bucket] = events
            return max(0, max_events - len(events))

    def reset(self) -> None:
        with self._lock:
            self.buckets.clear()


class _DbStore:
    """共享 SQLite 计数：同一 db 文件上多进程/多实例共享窗口。"""

    def __init__(self, db_path: str | Path) -> None:
        resolved = Path(db_path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(resolved), check_same_thread=False, timeout=5.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        # 迁移 028 已建表/索引；此处兜底保证未走迁移的直连场景也能用。
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS rate_limit_events ("
            " bucket TEXT NOT NULL, ts REAL NOT NULL)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rate_limit_events_bucket_ts"
            " ON rate_limit_events (bucket, ts)"
        )
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass

    def _prune_count(self, bucket: str, now: float, window_sec: int) -> int:
        conn = self.conn
        conn.execute(
            "DELETE FROM rate_limit_events WHERE bucket = ? AND ts < ?",
            (bucket, now - window_sec),
        )
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM rate_limit_events WHERE bucket = ?", (bucket,)
        ).fetchone()
        return int(row["n"])

    def _atomic(self, body: Any) -> Any:
        with self._lock:
            conn = self.conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                result = body(conn)
                conn.execute("COMMIT")
                return result
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    def enforce(self, bucket: str, now: float, max_events: int, window_sec: int) -> None:
        def _body(conn: sqlite3.Connection) -> None:
            count = self._prune_count(bucket, now, window_sec)
            if count >= max_events:
                raise ApiError(429, "TSB_RATE_LIMITED", "操作过于频繁，请稍后再试")
            conn.execute(
                "INSERT INTO rate_limit_events (bucket, ts) VALUES (?, ?)", (bucket, now)
            )

        self._atomic(_body)

    def remaining(self, bucket: str, now: float, max_events: int, window_sec: int) -> int:
        return self._atomic(lambda conn: max(0, max_events - self._prune_count(bucket, now, window_sec)))

    def reset(self) -> None:
        self._atomic(lambda conn: conn.execute("DELETE FROM rate_limit_events"))


_store: _MemoryStore | _DbStore = _MemoryStore()


def configure(db_path: str | Path) -> None:
    """把限流计数挂到指定 SQLite 库（生产 `create_app` lifespan 调用）。

    重复调用先关闭旧连接；新连接 WAL + `busy_timeout`，跨线程由 `_db_store` 内部锁串行化。
    """
    global _store
    _store.close()
    _store = _DbStore(db_path)


def close() -> None:
    """关闭共享连接并退回内存兜底（测试隔离/生命周期结束用）。"""
    global _store
    _store.close()
    _store = _MemoryStore()


def enforce(action: str, key: str, device_id: str = "") -> None:
    """记录一次动作；超出窗口阈值抛 429 `TSB_RATE_LIMITED`。

    `key` 通常为身份邮箱/用户标识或客户端 IP；`device_id` 用于按设备隔离维度。
    未知动作键不设限（仅在白名单动作上显式调用本函数）。
    """
    if action not in LIMITS:
        return
    max_events, window_sec = LIMITS[action]
    _store.enforce(_bucket_key(action, key, device_id), time.time(), max_events, window_sec)


def remaining(action: str, key: str, device_id: str = "") -> int:
    """查询窗口内剩余可调用次数（测试/诊断用，不参与业务）。"""
    if action not in LIMITS:
        return 0
    max_events, window_sec = LIMITS[action]
    return _store.remaining(_bucket_key(action, key, device_id), time.time(), max_events, window_sec)


def reset() -> None:
    """清空全部限流窗口（测试隔离用）；共享模式清表，内存模式清空字典。"""
    _store.reset()
