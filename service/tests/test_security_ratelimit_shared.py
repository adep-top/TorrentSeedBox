"""D48 共享模式：同一 SQLite db 上独立 limiter/连接共享窗口计数（docs/17 §E5）。"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from app import ratelimit
from app.db import connect
from app.errors import ApiError


@pytest.fixture()
def shared_db(tmp_path: Path) -> Iterator[Path]:
    db_path = tmp_path / "app.db"
    ratelimit.configure(db_path)
    yield db_path
    ratelimit.close()


def test_count_shared_between_independent_connections(shared_db: Path) -> None:
    # 两个独立 store（模拟两个进程/实例）连同一 db，计数互相同步。
    other = ratelimit._DbStore(shared_db)
    max_events, _window = ratelimit.LIMITS["device.danger"]
    for _ in range(3):
        ratelimit.enforce("device.danger", "actor-1", "dev-1")
    assert ratelimit.remaining("device.danger", "actor-1", "dev-1") == max_events - 3
    assert other.remaining("device.danger|actor-1|dev-1", time.time(), max_events, 60) == max_events - 3


def test_rejection_synchronized_across_stores(shared_db: Path) -> None:
    store_a = ratelimit._DbStore(shared_db)
    store_b = ratelimit._DbStore(shared_db)
    max_events, _window = ratelimit.LIMITS["device.danger"]
    bucket = "device.danger|actor-1|dev-1"
    for _ in range(max_events):
        store_a.enforce(bucket, time.time(), max_events, 60)
    # 达阈值后两个独立连接都同步拒绝
    with pytest.raises(ApiError) as exc_a:
        store_a.enforce(bucket, time.time(), max_events, 60)
    with pytest.raises(ApiError) as exc_b:
        store_b.enforce(bucket, time.time(), max_events, 60)
    assert exc_a.value.status == 429
    assert exc_a.value.code == "TSB_RATE_LIMITED"
    assert exc_b.value.status == 429
    assert exc_b.value.code == "TSB_RATE_LIMITED"


def test_window_recovers_after_expiry(shared_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ratelimit.enforce("auth.login", "1.2.3.4")
    base = time.time()
    monkeypatch.setattr(time, "time", lambda: base + 9999)
    assert ratelimit.remaining("auth.login", "1.2.3.4") == ratelimit.LIMITS["auth.login"][0]


def test_reset_clears_shared_table(shared_db: Path) -> None:
    ratelimit.enforce("device.danger", "actor-1", "dev-1")
    ratelimit.enforce("device.danger", "actor-2", "dev-2")
    ratelimit.reset()
    conn = connect(shared_db)
    try:
        count = conn.execute("SELECT COUNT(*) AS n FROM rate_limit_events").fetchone()["n"]
    finally:
        conn.close()
    assert count == 0
    assert ratelimit.remaining("device.danger", "actor-1", "dev-1") == ratelimit.LIMITS["device.danger"][0]


def test_isolation_by_action_key_device(shared_db: Path) -> None:
    ratelimit.enforce("device.danger", "actor-a", "dev-1")
    assert ratelimit.remaining("device.danger", "actor-b", "dev-1") == ratelimit.LIMITS["device.danger"][0]
    assert ratelimit.remaining("device.danger", "actor-a", "dev-2") == ratelimit.LIMITS["device.danger"][0]
    assert ratelimit.remaining("device.danger", "actor-a", "dev-1") == ratelimit.LIMITS["device.danger"][0] - 1
    # 不同动作键互不挤占
    assert ratelimit.remaining("auth.login", "actor-a", "dev-1") == ratelimit.LIMITS["auth.login"][0]


def test_unknown_action_unlimited_in_shared_mode(shared_db: Path) -> None:
    for _ in range(50):
        ratelimit.enforce("device.not_registered_action", "actor-x", "dev-x")
    assert ratelimit.remaining("device.not_registered_action", "actor-x", "dev-x") == 0
