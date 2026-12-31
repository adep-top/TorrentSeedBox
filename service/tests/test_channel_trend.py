"""Q2 通道健康趋势（channel_trend）单测（docs/17 §Q Q2）。

覆盖：按 Asia/Shanghai 自然日切桶、全空 / 部分天空态、days 钳制、UTC↔上海跨日边界、
样本占比之和为 1、time_sync 中位数与 poll_gap p50/p95 数值、只读不写库、路由权限与参数校验。
不连真机、不写生产库，全部用 tmp_path 本地夹具。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import __version__  # noqa: F401
from app.config import Settings
from app.db import connect, initialize_database
from app.main import create_app
from app.observability import ObservabilityService
from tests.conftest import sign_headers

SHANGHAI = "Asia/Shanghai"


@pytest.fixture(autouse=True)
def _freeze_obs_clock(monkeypatch: pytest.MonkeyPatch):
    """固定观测时钟：用例内显式注入固定 epoch，避免窗口/日期桶随真实时钟漂移。"""
    from app import observability as obs_mod

    monkeypatch.setattr(obs_mod, "_now", lambda: FIXED_NOW)
    yield


# 固定锚点：2026-12-25 12:00:00 +08:00（= 2026-12-25 04:00:00 UTC）
FIXED_NOW = int(datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone(timedelta(hours=8))).timestamp())


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_root=tmp_path / "data",
        gateway_secret="test-gateway-secret-0123456789",
    )


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return _make_settings(tmp_path)


@pytest.fixture()
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def _seed_task(
    conn: sqlite3.Connection,
    *,
    device_id: str,
    created_at: int,
    poll_gap_sec: int | None = None,
    clock_offset_sec: float | None = None,
    reported_at: int | None = None,
    picked_at: int | None = None,
    updated_at: int | None = None,
    state: str = "done",
) -> None:
    updated_at = updated_at if updated_at is not None else created_at
    conn.execute(
        "INSERT INTO device_tasks (device_id, action, state, result_code, result_msg, retries,"
        " created_at, updated_at, reported_at, detail, device_firmware, picked_at, poll_gap_sec,"
        " clock_offset_sec) VALUES (?, 'install', ?, 0, '', 0, ?, ?, ?, '{}', 'v49', ?, ?, ?)",
        (
            device_id,
            state,
            created_at,
            updated_at,
            reported_at,
            picked_at,
            poll_gap_sec,
            clock_offset_sec,
        ),
    )


def _trend(client: TestClient, days: int | None = None) -> dict[str, Any]:
    path = "/api/health-panel" if days is None else f"/api/health-panel?days={days}"
    resp = client.get(path, headers=sign_headers(method="GET", path=path))
    assert resp.status_code == 200, resp.text
    return resp.json()["channel_trend"]


# —— 空态：全空 / 部分天有数据 ——


def test_channel_trend_empty_returns_buckets_empty_and_note(settings: Settings, client: TestClient) -> None:
    initialize_database(settings)
    trend = _trend(client)
    assert trend["days"] == 7
    assert trend["timezone"] == SHANGHAI
    assert trend["empty"] is True
    assert trend["buckets"] == []
    assert "没有通道样本" in trend["note"]
    assert trend["day_range"]["start"] and trend["day_range"]["end"]


def test_channel_trend_partial_days_omits_empty_buckets(settings: Settings, client: TestClient) -> None:
    """只在今天和昨天有样本：不出桶补齐无样本日期，也不补 0 装作有样本。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        today = datetime.fromtimestamp(FIXED_NOW, timezone(timedelta(hours=8))).date()
        yesterday = today - timedelta(days=1)
        today_ts = int(datetime(today.year, today.month, today.day, 10, 0, tzinfo=timezone(timedelta(hours=8))).timestamp())
        yesterday_ts = int(datetime(yesterday.year, yesterday.month, yesterday.day, 10, 0, tzinfo=timezone(timedelta(hours=8))).timestamp())
        _seed_task(conn, device_id="sw-1", created_at=today_ts, poll_gap_sec=4, clock_offset_sec=-16.0)
        _seed_task(conn, device_id="sw-1", created_at=yesterday_ts, poll_gap_sec=6, clock_offset_sec=-16.0)
        conn.commit()
    finally:
        conn.close()

    trend = _trend(client)
    labels = [b["day"] for b in trend["buckets"]]
    assert labels == [yesterday.isoformat(), today.isoformat()]
    assert trend["empty"] is False
    for bucket in trend["buckets"]:
        assert bucket["sample_count"] == 1
        assert bucket["poll_gap"]["sample_count"] == 1
        assert bucket["time_sync"]["sample_count"] == 1


# —— days 钳制 / 参数校验 ——


def test_channel_trend_days_clamped(settings: Settings, client: TestClient) -> None:
    initialize_database(settings)
    trend = _trend(client, days=99999)
    assert trend["days"] == 30
    trend = _trend(client, days=0)
    assert trend["days"] == 1
    trend = _trend(client, days=-5)
    assert trend["days"] == 1


def test_channel_trend_invalid_days_rejected(client: TestClient) -> None:
    resp = client.get(
        "/api/health-panel?days=abc",
        headers=sign_headers(method="GET", path="/api/health-panel?days=abc"),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "TSB_INVALID_REQUEST"


# —— 按天切分 + 分类份额 + 中位数 / p95 ——


def test_channel_trend_classifies_samples_and_aggregates(settings: Settings, client: TestClient) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        today = datetime.fromtimestamp(FIXED_NOW, timezone(timedelta(hours=8))).date()
        def day_ts(hh: int) -> int:
            return int(datetime(today.year, today.month, today.day, hh, 0, tzinfo=timezone(timedelta(hours=8))).timestamp())
        # ok 样本 ×2（gap 4/6）、suspect ×1（140 > 84）、sleeping ×1（1848 ≥ 300）
        _seed_task(conn, device_id="sw-1", created_at=day_ts(9), poll_gap_sec=4, clock_offset_sec=-17.0)
        _seed_task(conn, device_id="sw-1", created_at=day_ts(9), poll_gap_sec=6, clock_offset_sec=-16.0)
        _seed_task(conn, device_id="sw-1", created_at=day_ts(10), poll_gap_sec=140, clock_offset_sec=-16.0)
        _seed_task(conn, device_id="sw-1", created_at=day_ts(11), poll_gap_sec=1848, clock_offset_sec=-19.0)
        conn.commit()
    finally:
        conn.close()

    trend = _trend(client, days=7)
    assert len(trend["buckets"]) == 1
    bucket = trend["buckets"][0]
    assert bucket["day"] == today.isoformat()
    assert bucket["state_counts"] == {"ok": 2, "sleeping": 1, "suspect": 1, "backlog": 0}
    assert bucket["sample_count"] == 4
    shares = bucket["shares"]
    assert abs(sum(shares.values()) - 1.0) < 1e-6
    assert shares["ok"] == pytest.approx(0.5)
    assert shares["sleeping"] == pytest.approx(0.25)
    assert shares["suspect"] == pytest.approx(0.25)
    # poll_gap：4 个样本中位数 = (6+140)/2=73，p95 插值落在 suspect 与 sleeping 之间（> 140）
    assert bucket["poll_gap"]["sample_count"] == 4
    assert bucket["poll_gap"]["p50_sec"] == 73.0
    assert bucket["poll_gap"]["p95_sec"] > 140
    # time_sync：中位数 (−17+−16)/2=−16.5
    assert bucket["time_sync"]["sample_count"] == 4
    assert bucket["time_sync"]["offset_sec"] == -16.5

    # 设备级条目与日级聚合一致
    assert len(bucket["devices"]) == 1
    device = bucket["devices"][0]
    assert device["device_id"] == "sw-1"
    assert device["state_counts"] == bucket["state_counts"]
    assert device["shares"] == shares


def test_channel_trend_time_sync_median_excludes_null(settings: Settings, client: TestClient) -> None:
    """旧行 clock_offset_sec=NULL 不进中位数样本，不被当成 0 偏差。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        today = datetime.fromtimestamp(FIXED_NOW, timezone(timedelta(hours=8))).date()
        def day_ts(hh: int) -> int:
            return int(datetime(today.year, today.month, today.day, hh, 0, tzinfo=timezone(timedelta(hours=8))).timestamp())
        _seed_task(conn, device_id="sw-1", created_at=day_ts(9), poll_gap_sec=4, clock_offset_sec=16.0)
        _seed_task(conn, device_id="sw-1", created_at=day_ts(9), poll_gap_sec=4, clock_offset_sec=16.0)
        _seed_task(conn, device_id="sw-1", created_at=day_ts(10), poll_gap_sec=4, clock_offset_sec=18.0)
        _seed_task(conn, device_id="sw-1", created_at=day_ts(10), poll_gap_sec=4, clock_offset_sec=None)
        conn.commit()
    finally:
        conn.close()

    trend = _trend(client)
    bucket = trend["buckets"][0]
    assert bucket["time_sync"]["sample_count"] == 3
    assert bucket["time_sync"]["offset_sec"] == 16.0


# —— UTC ↔ Asia/Shanghai 跨日边界 ——


def test_channel_trend_utc_shanghai_day_boundary(settings: Settings, client: TestClient) -> None:
    """UTC 15:59:59 = 上海 23:59:59（前一天）；UTC 16:00:00 = 上海次日 00:00:00。"""
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        # 2026-12-24 15:59:59 UTC → 上海 2026-12-24 23:59:59
        before = int(datetime(2026, 12, 24, 15, 59, 59, tzinfo=UTC).timestamp())
        # 2026-12-24 16:00:00 UTC → 上海 2026-12-25 00:00:00
        at_midnight = int(datetime(2026, 12, 24, 16, 0, 0, tzinfo=UTC).timestamp())
        _seed_task(conn, device_id="sw-1", created_at=before, poll_gap_sec=4, clock_offset_sec=-16.0)
        _seed_task(conn, device_id="sw-1", created_at=at_midnight, poll_gap_sec=4, clock_offset_sec=-16.0)
        conn.commit()
    finally:
        conn.close()

    trend = _trend(client, days=7)
    by_day = {b["day"]: b for b in trend["buckets"]}
    assert set(by_day) == {"2026-12-24", "2026-12-25"}
    assert by_day["2026-12-24"]["sample_count"] == 1
    assert by_day["2026-12-25"]["sample_count"] == 1


# —— 只读：不写库 / 权限矩阵 ——


def test_channel_trend_does_not_write_database(settings: Settings) -> None:
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        today = datetime.fromtimestamp(FIXED_NOW, timezone(timedelta(hours=8))).date()
        day_ts = int(datetime(today.year, today.month, today.day, 10, 0, tzinfo=timezone(timedelta(hours=8))).timestamp())
        _seed_task(conn, device_id="sw-1", created_at=day_ts, poll_gap_sec=4, clock_offset_sec=-16.0)
        conn.commit()
    finally:
        conn.close()

    def snapshot() -> dict[str, Any]:
        conn = connect(settings.db_path)
        try:
            return {
                "settings": [(r["key"], r["value"]) for r in conn.execute("SELECT key, value FROM settings ORDER BY key")],
                "tasks": int(conn.execute("SELECT COUNT(*) AS c FROM device_tasks").fetchone()["c"]),
            }
        finally:
            conn.close()

    svc = ObservabilityService(settings)
    before = snapshot()
    svc.health_panel(days=7)
    svc.health_panel(days=30)
    after = snapshot()
    assert after == before


def test_channel_trend_permission_matrix(client: TestClient) -> None:
    anonymous = client.get("/api/health-panel?days=7")
    assert anonymous.status_code == 401
    readonly = client.get(
        "/api/health-panel?days=7",
        headers=sign_headers(method="GET", path="/api/health-panel?days=7", email="readonly@example.com"),
    )
    assert readonly.status_code == 403
    admin = client.get(
        "/api/health-panel?days=7",
        headers=sign_headers(method="GET", path="/api/health-panel?days=7"),
    )
    assert admin.status_code == 200
    assert admin.json()["channel_trend"] is not None
