"""J1 相册定时增量自动同步（docs/17 §J J1；docs/05 §J1）。

职责边界（硬约束）：
- **默认关闭**：`media.auto_sync_enabled=false`；开启须管理员二次确认（`confirmed=true`），
  写入走既有 settings key-value 框架与既有审计框架。
- **复用既有 5s 调度循环**：由 `_device_jobs_loop` 每轮调用 `run_scheduled`，不新起线程；
  到点（`now - last_run_at >= interval_minutes * 60`）才逐设备触发既有
  `MediaSyncService.start_sync` 异步任务入口；复用既有游标去重 / dead_dirs 跳过 /
  不删设备原文件。
- **在途跳过**：库内 `device_media_sync.state = running` 的设备跳过并记 reason
  `in_progress`，不叠加新一轮；离线设备跳过记 `offline`；失败不阻塞其余设备。
- **失败不刷屏**：触发失败复用 `NotificationService` 去重键 / 冷却窗口，同设备同原因
  冷却内不重复外发；离线跳过不另发告警（与既有离线巡检口径不双发）。
- **状态落库**：最近一次触发时间 / 结果 / 原因 / 下次预计 / 分设备结果持久化在
  settings `media.auto_sync.state`（非 API 可编辑键）。
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from typing import Any

from .config import Settings
from .db import connect, read_setting, write_settings
from .errors import ApiError
from .media_sync import _validate_subdir

_logger = logging.getLogger("tsb.media_auto_sync")

_STATE_KEY = "media.auto_sync.state"

_DEFAULTS: dict[str, Any] = {
    "media.auto_sync_enabled": False,
    "media.auto_sync_interval_minutes": 360,
    "media.auto_sync_subdir": "",
    "media.auto_sync_limit": 0,
}

# 与 media_sync `_MAX_LIMIT` 同口径；0 = 不限（传给 start_sync 的 limit 为 None）。
_MAX_LIMIT = 50
_MIN_INTERVAL_MIN = 5
_MAX_INTERVAL_MIN = 1440


def _now() -> int:
    return int(time.time())


class MediaAutoSyncService:
    """定时相册同步调度：门控 / 到期判定 / 在途跳过 / 离线跳过 / 失败告警去重。"""

    def __init__(
        self,
        settings: Settings,
        devices: Any,
        media_sync: Any,
        notifier: Any | None = None,
    ) -> None:
        self.settings = settings
        self.devices = devices
        self.media_sync = media_sync
        self.notifier = notifier
        self._lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    # —— 配置读取（与 settings.py 范围口径一致；防御性夹紧） ——

    def _config(self, conn: sqlite3.Connection) -> dict[str, Any]:
        cfg: dict[str, Any] = {}
        for key, default in _DEFAULTS.items():
            raw = read_setting(conn, key)
            if raw is None:
                cfg[key] = default
            elif isinstance(default, bool):
                cfg[key] = bool(raw)
            elif isinstance(default, int):
                try:
                    cfg[key] = int(raw)
                except (TypeError, ValueError):
                    cfg[key] = default
            else:
                cfg[key] = str(raw or "").strip()
        cfg["media.auto_sync_interval_minutes"] = max(
            _MIN_INTERVAL_MIN,
            min(_MAX_INTERVAL_MIN, int(cfg["media.auto_sync_interval_minutes"])),
        )
        cfg["media.auto_sync_limit"] = max(0, min(_MAX_LIMIT, int(cfg["media.auto_sync_limit"])))
        subdir_norm = _validate_subdir(str(cfg["media.auto_sync_subdir"]))
        cfg["media.auto_sync_subdir"] = subdir_norm if subdir_norm else ""
        return cfg

    def _state(self, conn: sqlite3.Connection) -> dict[str, Any]:
        raw = read_setting(conn, _STATE_KEY)
        return raw if isinstance(raw, dict) else {}

    def status(self) -> dict[str, Any]:
        """只读状态：配置回显 + 最近一轮结果 / 下次预计 / 分设备结果。"""
        conn = self._connect()
        try:
            cfg = self._config(conn)
            state = self._state(conn)
        finally:
            conn.close()
        last_run_at = int(state.get("last_run_at") or 0)
        interval_sec = int(cfg["media.auto_sync_interval_minutes"]) * 60
        next_due_at = last_run_at + interval_sec if last_run_at else None
        return {
            "enabled": bool(cfg["media.auto_sync_enabled"]),
            "config": {
                "enabled": bool(cfg["media.auto_sync_enabled"]),
                "interval_minutes": int(cfg["media.auto_sync_interval_minutes"]),
                "subdir": str(cfg["media.auto_sync_subdir"] or ""),
                "limit": int(cfg["media.auto_sync_limit"]),
            },
            "last_run_at": last_run_at or None,
            "last_result": state.get("last_result") or None,
            "last_reason": state.get("last_reason") or "",
            "next_due_at": next_due_at,
            "devices": state.get("devices") or {},
        }

    # —— 后台 tick ——

    def run_scheduled(self) -> dict[str, Any]:
        """后台循环入口；门控 / 到期判定 / 逐设备触发；异常隔离不拖垮主循环。"""
        with self._lock:
            conn = self._connect()
            try:
                cfg = self._config(conn)
                state = self._state(conn)
                now = _now()
                if not cfg["media.auto_sync_enabled"]:
                    return {"skipped": "disabled", "devices": {}}

                last_run_at = int(state.get("last_run_at") or 0)
                interval_sec = int(cfg["media.auto_sync_interval_minutes"]) * 60
                if last_run_at and now - last_run_at < interval_sec:
                    self._persist_state(
                        conn,
                        now=now,
                        result="skipped",
                        reason="not_due",
                        devices=state.get("devices") or {},
                    )
                    return {"skipped": "not_due", "devices": {}}

                device_rows = self.devices.list_devices()
                outcomes: dict[str, Any] = {}
                for dev in device_rows:
                    device_id = str(dev.get("device_id") or "")
                    if not device_id:
                        continue
                    outcomes[device_id] = self._sync_one(conn, cfg, dev, now)

                failed = [
                    dev_id
                    for dev_id, outcome in outcomes.items()
                    if outcome.get("status") == "failed"
                ]
                result = "failed" if failed else "ok"
                self._persist_state(
                    conn,
                    now=now,
                    result=result,
                    reason="",
                    devices=outcomes,
                )
                return {"result": result, "devices": outcomes}
            finally:
                conn.close()

    def _sync_one(
        self,
        conn: sqlite3.Connection,
        cfg: dict[str, Any],
        dev: Any,
        now: int,
    ) -> dict[str, Any]:
        device_id = str(dev.get("device_id") or "")
        # 在途：库内 running 直接跳过，不叠加新一轮（含 queued 语义）。
        row = conn.execute(
            "SELECT state FROM device_media_sync WHERE device_id = ?", (device_id,)
        ).fetchone()
        if row is not None and str(row["state"]) == "running":
            return {"status": "skipped", "reason": "in_progress", "at": now}

        # 离线预检（与 start_sync 同口径）；离线跳过不发告警，避免与既有离线巡检双发。
        if self.devices._is_offline(dev, now):
            return {"status": "skipped", "reason": "offline", "at": now}

        limit_raw = int(cfg["media.auto_sync_limit"])
        try:
            status = self.media_sync.start_sync(
                device_id,
                actor="scheduled",
                subdir=str(cfg["media.auto_sync_subdir"] or ""),
                limit=limit_raw or None,
            )
            return {
                "status": "triggered",
                "at": now,
                "queued": bool(status.get("queued")),
                "subdir": str(cfg["media.auto_sync_subdir"] or ""),
                "limit": limit_raw,
            }
        except ApiError as exc:
            if exc.code == "TSB_DEVICE_OFFLINE":
                return {"status": "skipped", "reason": "offline", "at": now}
            if exc.code == "TSB_SYNC_ALREADY_RUNNING":
                return {"status": "skipped", "reason": "in_progress", "at": now}
            self._notify_fail(device_id, exc.message)
            return {"status": "failed", "reason": str(exc.message), "at": now}
        except Exception as exc:  # noqa: BLE001 —— 单设备异常不阻塞其余设备与后台循环
            _logger.exception("定时相册同步触发失败：device=%s", device_id)
            self._notify_fail(device_id, f"{type(exc).__name__}: {exc}")
            return {"status": "failed", "reason": str(exc), "at": now}

    def _notify_fail(self, device_id: str, message: str) -> None:
        if self.notifier is None:
            return
        try:
            self.notifier.notify(
                device_id=device_id,
                event_type="device_alert",
                level="warning",
                message=f"定时相册同步失败：{message}",
                detail={
                    "alert_key": f"media_auto_sync:fail:{device_id}",
                    "alert_type": "media_auto_sync_failed",
                },
                dedup_key=f"media_auto_sync:fail:{device_id}",
            )
        except Exception:  # noqa: BLE001 —— 告警失败不影响调度主流程
            _logger.exception("定时相册同步失败告警投递失败：device=%s", device_id)

    def _persist_state(
        self,
        conn: sqlite3.Connection,
        *,
        now: int,
        result: str,
        reason: str,
        devices: dict[str, Any],
    ) -> None:
        state = {
            "last_run_at": now,
            "last_result": result,
            "last_reason": reason,
            "devices": devices,
        }
        write_settings(conn, {_STATE_KEY: state})
