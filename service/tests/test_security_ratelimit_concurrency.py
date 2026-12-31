"""D48 共享限流：真实多进程 + 并发线程/端到端路由验证（docs/17 §E5，docs/13 §18/§20）。

覆盖口径：
- 两个独立子进程（模拟两个应用实例/worker）连同一临时 SQLite DB，窗口计数跨进程共享；
- 达阈值后两个进程都返回 429 `TSB_RATE_LIMITED`；
- 多进程并发 + 进程内多线程并发下，总放行次数不超过 LIMITS 上限，无 SQLite busy/locked 错误；
- 共享连接 WAL + `busy_timeout` pragma 在线；configure 切换库后窗口不串库；
- 真实 HTTP 路由（dispatch install）触发 429，审计落 `status_code=429` / `result=error`。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import ratelimit
from app.config import Settings
from app.db import connect
from app.engine import FakeTorrentEngine
from app.errors import ApiError
from app.main import create_app
from tests.conftest import TEST_SECRET, sign_headers

SERVICE_ROOT = Path(__file__).resolve().parents[1]

# 子进程入口：独立解释器、独立内存空间，仅通过同一个 DB 文件共享窗口。
_CHILD_CODE = """
import json, sys, threading
from app import ratelimit
from app.errors import ApiError

db_path, action, key, device, mode = sys.argv[1:6]
arg = sys.argv[6] if len(sys.argv) > 6 else ""
ratelimit.configure(db_path)

result = {"accepted": 0, "rejected": 0, "errors": [], "remaining": None, "code": None}

def one() -> None:
    try:
        ratelimit.enforce(action, key, device)
        result["accepted"] += 1
    except ApiError as exc:
        result["rejected"] += 1
        result["code"] = exc.code
    except Exception as exc:  # noqa: BLE001 - 子进程须把任何异常回传父进程断言
        result["errors"].append(f"{type(exc).__name__}: {exc}")

if mode == "enforce":
    for _ in range(int(arg)):
        one()
elif mode == "probe":
    pass
elif mode == "hammer":
    attempts, threads = int(arg), int(sys.argv[7])
    barrier = threading.Barrier(threads)

    def worker() -> None:
        barrier.wait()
        for _ in range(attempts):
            one()

    pool = [threading.Thread(target=worker) for _ in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()

result["remaining"] = ratelimit.remaining(action, key, device)
print(json.dumps(result))
"""


def _run_child(
    db_path: Path,
    action: str,
    key: str,
    device: str,
    mode: str,
    *args: object,
    timeout: float = 30.0,
) -> dict:
    """起一个独立子进程跑限流计数，返回其 JSON 结果。"""
    env = {**os.environ, "PYTHONPATH": str(SERVICE_ROOT)}
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            _CHILD_CODE,
            str(db_path),
            action,
            key,
            device,
            mode,
            *[str(a) for a in args],
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise AssertionError(f"限流子进程退出 {proc.returncode}: {proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.fixture()
def shared_db(tmp_path: Path) -> Iterator[Path]:
    db_path = tmp_path / "app.db"
    ratelimit.configure(db_path)
    yield db_path
    ratelimit.close()


def test_two_processes_share_window_count(shared_db: Path) -> None:
    """进程 A 计入 3 次后，进程 B 与父进程都能读到共享后的剩余额度。"""
    max_events, _ = ratelimit.LIMITS["device.danger"]
    first = _run_child(shared_db, "device.danger", "actor-p", "dev-p", "enforce", 3)
    other = _run_child(shared_db, "device.danger", "actor-p", "dev-p", "probe")
    assert first["accepted"] == 3
    assert first["errors"] == []
    assert other["remaining"] == max_events - 3
    assert ratelimit.remaining("device.danger", "actor-p", "dev-p") == max_events - 3


def test_two_processes_both_reject_after_threshold(shared_db: Path) -> None:
    """达阈值后，两个独立进程的后续调用都被 429 `TSB_RATE_LIMITED` 拒绝。"""
    max_events, _ = ratelimit.LIMITS["device.danger"]
    filled = _run_child(shared_db, "device.danger", "actor-q", "dev-q", "enforce", max_events)
    later_a = _run_child(shared_db, "device.danger", "actor-q", "dev-q", "enforce", 1)
    later_b = _run_child(shared_db, "device.danger", "actor-q", "dev-q", "enforce", 1)
    assert filled["accepted"] == max_events
    for result in (later_a, later_b):
        assert result["rejected"] == 1
        assert result["code"] == "TSB_RATE_LIMITED"
        assert result["errors"] == []


def test_two_processes_concurrent_accept_at_most_limit(shared_db: Path) -> None:
    """两个进程各 8 线程并发冲击同一桶：总放行 ≤ 上限，其余 429，无 busy/locked。"""
    max_events, _ = ratelimit.LIMITS["device.danger"]
    processes, threads, attempts = 2, 8, 20
    children = [
        _run_child(shared_db, "device.danger", "actor-c", "dev-c", "hammer", attempts, threads)
        for _ in range(processes)
    ]
    accepted = sum(c["accepted"] for c in children)
    rejected = sum(c["rejected"] for c in children)
    assert accepted == max_events
    assert rejected == processes * threads * attempts - max_events
    assert all(c["errors"] == [] for c in children)

    bucket = "device.danger|actor-c|dev-c"
    conn = connect(shared_db)
    try:
        rows = conn.execute(
            "SELECT COUNT(*) AS n FROM rate_limit_events WHERE bucket = ?", (bucket,)
        ).fetchone()["n"]
    finally:
        conn.close()
    assert rows == max_events


def test_in_process_threads_accept_at_most_limit(shared_db: Path) -> None:
    """进程内 16 线程 × 40 次并发：放行恰为上限，拒绝数补齐，无 OperationalError。"""
    max_events, _ = ratelimit.LIMITS["device.danger"]
    threads, attempts = 16, 40
    accepted = 0
    rejected = 0
    errors: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        nonlocal accepted, rejected
        for _ in range(attempts):
            try:
                ratelimit.enforce("device.danger", "actor-t", "dev-t")
                with lock:
                    accepted += 1
            except ApiError as exc:
                assert exc.code == "TSB_RATE_LIMITED"
                with lock:
                    rejected += 1
            except sqlite3.OperationalError as exc:
                errors.append(str(exc))

    pool = [threading.Thread(target=worker) for _ in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()

    assert accepted == max_events
    assert rejected == threads * attempts - max_events
    assert errors == []


def test_db_store_wal_and_busy_timeout_pragma(shared_db: Path) -> None:
    """共享连接确认 WAL 模式与 busy_timeout=5000 在线（跨进程写等待/重试底座）。"""
    store = ratelimit._DbStore(shared_db)
    try:
        journal = store.conn.execute("PRAGMA journal_mode").fetchone()[0]
        busy = store.conn.execute("PRAGMA busy_timeout").fetchone()[0]
    finally:
        store.close()
    assert journal == "wal"
    assert busy == 5000


def test_reconfigure_switches_window_to_new_db(tmp_path: Path) -> None:
    """configure 切换到第二个 DB 后，旧窗口不串入新库；切回旧库额度仍在。"""
    db1 = tmp_path / "one.db"
    db2 = tmp_path / "two.db"
    max_events, _ = ratelimit.LIMITS["device.danger"]

    ratelimit.configure(db1)
    ratelimit.enforce("device.danger", "actor-r", "dev-r")
    ratelimit.configure(db2)
    assert ratelimit.remaining("device.danger", "actor-r", "dev-r") == max_events

    ratelimit.configure(db1)
    assert ratelimit.remaining("device.danger", "actor-r", "dev-r") == max_events - 1
    ratelimit.close()


def test_dispatch_route_429_recorded_in_audit(tmp_path: Path) -> None:
    """真实 HTTP 路由：install 限流触发 429，审计落 status_code=429 / result=error。"""
    settings = Settings(
        data_root=tmp_path / "data",
        gateway_secret=TEST_SECRET,
        gateway_max_skew_sec=60,
        public_base_url="https://box.adep.top",
    )
    engine = FakeTorrentEngine(settings)
    with TestClient(create_app(settings, engine=engine)) as client:
        created = client.post(
            "/api/devices",
            json={"name": "限流设备"},
            headers=sign_headers(method="POST", path="/api/devices"),
        ).json()
        device_id = created["device"]["device_id"]
        path = f"/api/devices/{device_id}/dispatch"
        headers = sign_headers(method="POST", path=path)

        limit = ratelimit.LIMITS["device.install"][0]
        last = None
        for _ in range(limit + 1):
            last = client.post(
                path,
                json={"action": "install", "nsp_url": "https://box.adep.top/s/t/demo.nsp"},
                headers=headers,
            )
        assert last is not None
        assert last.status_code == 429
        assert last.json()["error"]["code"] == "TSB_RATE_LIMITED"

        conn = connect(settings.db_path)
        try:
            rows = conn.execute(
                "SELECT status_code, result, actor_email, path FROM audit_logs "
                "WHERE path = ? AND status_code = 429",
                (path,),
            ).fetchall()
        finally:
            conn.close()
        assert rows, "429 限流拒绝未落审计记录"
        assert rows[0]["result"] == "error"
        assert rows[0]["actor_email"] == "adep@foxmail.com"
    ratelimit.close()
