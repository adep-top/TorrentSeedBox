"""可热生效设置服务（S6 / S4 增强）：校验、读写 settings 表并应用到引擎。"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Mapping
from typing import Any

from .config import Settings
from .db import connect, read_setting, write_settings
from .engine import EngineError, TorrentEngine
from .errors import ApiError
from .retry_policy import validate_retry_actions
from .trackers import DEFAULT_PUBLIC_TRACKERS, TrackerListError, normalize_tracker_list

_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# key -> (kind, min, max)
EDITABLE_SETTINGS: dict[str, tuple[str, int | None, int | None]] = {
    "bt.global_download_limit": ("int", 0, 10**12),
    "bt.global_upload_limit": ("int", 0, 10**12),
    "bt.min_free_space_gb": ("int", 0, 10**6),
    "bt.seed_after_download": ("bool", None, None),
    "bt.auto_public_trackers": ("bool", None, None),
    "bt.extra_trackers": ("str_list", None, None),
    "bt.max_active_downloads": ("int", 0, 1000),
    "bt.max_active_seeds": ("int", 0, 10000),
    "bt.slow_skip_hours": ("int", 0, 720),
    "bt.seed_ratio_limit": ("float", 0, 100),
    "bt.seed_time_limit_hours": ("int", 0, 100000),
    "catalog.sync_interval_hours": ("int", 1, 720),
    "share.default_expire_days": ("int", 0, 3650),
    "share.global_download_limit": ("int", 0, 10**12),
    "share.max_concurrent_downloads": ("int", 0, 1000),
    "alert.enabled": ("bool", None, None),
    "alert.cooldown_minutes": ("int", 1, 1440),
    "publish.keep_releases": ("int", 1, 20),
    # D4 事件通知（Webhook 地址不入库，只走环境变量/配置文件引用）
    "notify.enabled": ("bool", None, None),
    "notify.on_install": ("bool", None, None),
    "notify.on_device_state": ("bool", None, None),
    "notify.on_transfer": ("bool", None, None),
    "notify.on_screenshot_fail": ("bool", None, None),
    "notify.rate_limit_per_minute": ("int", 1, 600),
    "notify.dedup_window_sec": ("int", 10, 3600),
    "notify.device_offline_cooldown_minutes": ("int", 30, 10080),
    # D4 自动化规则（危险动作默认关闭）
    "automation.retry_failed": ("bool", None, None),
    "automation.max_retries": ("int", 0, 5),
    "automation.timeout_cleanup_sec": ("int", 0, 86400),
    "automation.on_install_done_action": ("str", None, None),
    # D4 收口：重试范围限定（设备 / 动作 / 时间窗 / 并发）
    "automation.retry_devices": ("plain_list", None, None),
    "automation.retry_actions": ("plain_list", None, None),
    "automation.retry_window_sec": ("int", 0, 86400),
    "automation.retry_max_concurrent": ("int", 1, 20),
    # E4 设备可观测性告警阈值（默认保守，不刷屏）
    "alert.device_enabled": ("bool", None, None),
    "alert.device_offline_after_sec": ("int", 30, 3600),
    "alert.device_storage_free_mb": ("int", 0, 10**6),
    "alert.device_convert_fail_rate": ("float", 0, 1),
    "alert.device_min_samples": ("int", 1, 100),
    "alert.device_convert_duration_sec": ("int", 0, 86400),
    "alert.device_consecutive_failures": ("int", 1, 50),
    "alert.device_cooldown_minutes": ("int", 1, 1440),
    "alert.device_silenced": ("plain_list", None, None),
    # M1 设备通道健康（sleeping/suspect/backlog 分类阈值；默认只提示不放大推送）
    "channel.gap_budget_sec": ("int", 5, 3600),
    "channel.suspect_gap_sec": ("int", 5, 86400),
    "channel.sleep_gap_sec": ("int", 60, 86400),
    "channel.stale_last_seen_sec": ("int", 30, 3600),
    "channel.backlog_report_sec": ("int", 5, 86400),
    "channel.min_samples": ("int", 1, 100),
    "channel.alert_enabled": ("bool", None, None),
    "channel.alert_cooldown_minutes": ("int", 30, 10080),
    # N1 设备时钟偏差（server now − device_now）：notice/warn 阈值 + 告警开关与冷却
    "clock.notice_sec": ("int", 0, 3600),
    "clock.warn_sec": ("int", 1, 86400),
    "clock.alert_enabled": ("bool", None, None),
    "clock.alert_cooldown_minutes": ("int", 30, 10080),
    # F3 定时维护与存储巡检（默认关闭 / 保守阈值；清理默认 dry-run）
    "maintenance.cleanup_enabled": ("bool", None, None),
    "maintenance.dry_run": ("bool", None, None),
    "maintenance.retention_days": ("int", 1, 3650),
    "maintenance.cleanup_scopes": ("plain_list", None, None),
    "maintenance.storage_enabled": ("bool", None, None),
    "maintenance.storage_free_mb": ("int", 0, 10**6),
    "maintenance.storage_free_pct": ("int", 0, 100),
    "maintenance.offline_enabled": ("bool", None, None),
    "maintenance.offline_after_sec": ("int", 30, 3600),
    "maintenance.alert_cooldown_minutes": ("int", 1, 1440),
    # J1 相册定时增量自动同步（默认关闭；间隔/子目录/限额保守）
    "media.auto_sync_enabled": ("bool", None, None),
    "media.auto_sync_interval_minutes": ("int", 5, 1440),
    "media.auto_sync_subdir": ("str_opt", None, None),
    "media.auto_sync_limit": ("int", 0, 50),
    # §S S1 SQLite 在线备份（默认关闭；间隔/保留天数/目录/失败告警冷却保守）
    "backup.enabled": ("bool", None, None),
    "backup.interval_minutes": ("int", 5, 10080),
    "backup.keep_days": ("int", 1, 3650),
    "backup.dir": ("str_opt", None, None),
    "backup.alert_cooldown_minutes": ("int", 1, 1440),
}

# 重试范围限定键：开关开启期间调整这些键同样视为扩大/变更重试范围，须二次确认。
_RETRY_SCOPE_KEYS = frozenset(
    {
        "automation.retry_devices",
        "automation.retry_actions",
        "automation.retry_window_sec",
        "automation.retry_max_concurrent",
    }
)

SETTING_DEFAULTS: dict[str, Any] = {
    "bt.global_download_limit": 0,
    "bt.global_upload_limit": 0,
    "bt.min_free_space_gb": 50,
    "bt.seed_after_download": True,
    "bt.auto_public_trackers": True,
    "bt.extra_trackers": list(DEFAULT_PUBLIC_TRACKERS),
    "bt.max_active_downloads": 3,
    "bt.max_active_seeds": 0,
    "bt.slow_skip_hours": 6,
    "bt.seed_ratio_limit": 0.0,
    "bt.seed_time_limit_hours": 0,
    "catalog.sync_interval_hours": 12,
    "share.default_expire_days": 0,
    "share.global_download_limit": 0,
    "share.max_concurrent_downloads": 0,
    "alert.enabled": True,
    "alert.cooldown_minutes": 15,
    "publish.keep_releases": 5,
    "notify.enabled": True,
    "notify.on_install": True,
    "notify.on_device_state": True,
    "notify.on_transfer": True,
    "notify.on_screenshot_fail": True,
    "notify.rate_limit_per_minute": 20,
    "notify.dedup_window_sec": 600,
    "notify.device_offline_cooldown_minutes": 360,
    "automation.retry_failed": False,
    "automation.max_retries": 1,
    "automation.timeout_cleanup_sec": 1800,
    "automation.on_install_done_action": "none",
    "automation.retry_devices": [],
    "automation.retry_actions": [],
    "automation.retry_window_sec": 0,
    "automation.retry_max_concurrent": 2,
    "alert.device_enabled": True,
    "alert.device_offline_after_sec": 90,
    "alert.device_storage_free_mb": 2048,
    "alert.device_convert_fail_rate": 0.5,
    "alert.device_min_samples": 3,
    "alert.device_convert_duration_sec": 1800,
    "alert.device_consecutive_failures": 3,
    "alert.device_cooldown_minutes": 30,
    "alert.device_silenced": [],
    "channel.gap_budget_sec": 28,
    "channel.suspect_gap_sec": 84,
    "channel.sleep_gap_sec": 300,
    "channel.stale_last_seen_sec": 90,
    "channel.backlog_report_sec": 60,
    "channel.min_samples": 3,
    "channel.alert_enabled": True,
    "channel.alert_cooldown_minutes": 360,
    "clock.notice_sec": 5,
    "clock.warn_sec": 120,
    "clock.alert_enabled": True,
    "clock.alert_cooldown_minutes": 720,
    "maintenance.cleanup_enabled": False,
    "maintenance.dry_run": True,
    "maintenance.retention_days": 14,
    "maintenance.cleanup_scopes": ["convert_products"],
    "maintenance.storage_enabled": False,
    "maintenance.storage_free_mb": 2048,
    "maintenance.storage_free_pct": 10,
    "maintenance.offline_enabled": False,
    "maintenance.offline_after_sec": 90,
    "maintenance.alert_cooldown_minutes": 30,
    "media.auto_sync_enabled": False,
    "media.auto_sync_interval_minutes": 360,
    "media.auto_sync_subdir": "",
    "media.auto_sync_limit": 0,
    "backup.enabled": False,
    "backup.interval_minutes": 1440,
    "backup.keep_days": 7,
    "backup.dir": "",
    "backup.alert_cooldown_minutes": 30,
}


class SettingsService:
    def __init__(
        self, settings: Settings, engine: TorrentEngine, *, tasks: Any | None = None
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.tasks = tasks
        self._lock = threading.RLock()

    def _connect(self):  # type: ignore[no-untyped-def]
        return connect(self.settings.db_path)

    def _read(self, conn) -> dict[str, Any]:  # type: ignore[no-untyped-def]
        values: dict[str, Any] = {}
        for key in EDITABLE_SETTINGS:
            raw = read_setting(conn, key)
            if raw is None:
                raw = SETTING_DEFAULTS[key]
            kind = EDITABLE_SETTINGS[key][0]
            if kind == "bool":
                values[key] = bool(raw)
            elif kind in ("str_list", "plain_list"):
                if isinstance(raw, (list, tuple)):
                    values[key] = [str(item).strip() for item in raw if str(item).strip()]
                else:
                    values[key] = list(SETTING_DEFAULTS[key])
            elif kind == "str":
                values[key] = str(raw or SETTING_DEFAULTS[key]).strip()
            elif kind == "str_opt":
                values[key] = str(raw or "").strip()
            elif kind == "float":
                try:
                    values[key] = float(raw)
                except (TypeError, ValueError):
                    values[key] = float(SETTING_DEFAULTS[key])
            else:
                try:
                    values[key] = int(raw)
                except (TypeError, ValueError):
                    values[key] = int(SETTING_DEFAULTS[key])
        return values

    def get_settings(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            return self._read(conn)
        finally:
            conn.close()

    def update_settings(self, payload: Mapping[str, Any], confirmed: Any = False) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为 JSON 对象")
        raw = payload.get("settings") if isinstance(payload.get("settings"), Mapping) else payload
        if not isinstance(raw, Mapping):
            raise ApiError(400, "TSB_INVALID_REQUEST", "设置须为 JSON 对象")
        unknown = sorted(str(key) for key in raw if key not in EDITABLE_SETTINGS)
        if unknown:
            raise ApiError(
                400, "TSB_INVALID_REQUEST", f"不可修改或未知的设置项：{', '.join(unknown)}"
            )
        updates: dict[str, Any] = {}
        for key, value in raw.items():
            kind, minimum, maximum = EDITABLE_SETTINGS[key]
            if kind == "bool":
                if not isinstance(value, bool):
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 须为布尔值")
                updates[key] = value
            elif kind == "str_list":
                try:
                    updates[key] = normalize_tracker_list(value)
                except TrackerListError as cause:
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 非法：{cause}") from cause
            elif kind == "plain_list":
                if not isinstance(value, (list, tuple)) or not all(isinstance(i, str) for i in value):
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 须为字符串数组")
                if key == "automation.retry_actions":
                    try:
                        updates[key] = validate_retry_actions(list(value))
                    except ValueError as cause:
                        raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 非法：{cause}") from cause
                elif key == "maintenance.cleanup_scopes":
                    from .maintenance import CLEANUP_SCOPES

                    cleaned = [str(i).strip() for i in value if str(i).strip()]
                    bad = [item for item in cleaned if item not in CLEANUP_SCOPES]
                    if bad:
                        raise ApiError(
                            400,
                            "TSB_INVALID_REQUEST",
                            f"{key} 含非法清理范围：{', '.join(bad)}；可选：{', '.join(CLEANUP_SCOPES)}",
                        )
                    updates[key] = list(dict.fromkeys(cleaned))
                else:
                    cleaned = [str(i).strip() for i in value if str(i).strip()]
                    bad = [item for item in cleaned if not _DEVICE_ID_RE.fullmatch(item)]
                    if bad:
                        raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 含非法设备 ID：{', '.join(bad)}")
                    updates[key] = list(dict.fromkeys(cleaned))
            elif kind == "str":
                if not isinstance(value, str) or not value.strip():
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 须为非空字符串")
                value = value.strip()
                if key == "automation.on_install_done_action" and value not in ("none", "shutdown"):
                    raise ApiError(
                        400, "TSB_INVALID_REQUEST", "on_install_done_action 须为 none 或 shutdown"
                    )
                updates[key] = value
            elif kind == "str_opt":
                if not isinstance(value, str):
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 须为字符串")
                value = value.strip()
                if key == "media.auto_sync_subdir":
                    from .media_sync import _validate_subdir

                    if _validate_subdir(value) is None:
                        raise ApiError(
                            400, "TSB_INVALID_REQUEST", "subdir 含非法字符或路径穿越段"
                        )
                updates[key] = value
            elif kind == "float":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 须为数字")
                if minimum is not None and value < minimum:
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 不能小于 {minimum}")
                if maximum is not None and value > maximum:
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 不能大于 {maximum}")
                updates[key] = round(float(value), 4)
            else:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 须为整数")
                if minimum is not None and value < minimum:
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 不能小于 {minimum}")
                if maximum is not None and value > maximum:
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 不能大于 {maximum}")
                updates[key] = int(value)
        if not updates:
            raise ApiError(400, "TSB_INVALID_REQUEST", "没有可更新的设置项")
        with self._lock:
            conn = self._connect()
            try:
                old = self._read(conn)
                retry_turned_on = (
                    not bool(old["automation.retry_failed"])
                    and updates.get("automation.retry_failed") is True
                )
                shutdown_turned_on = (
                    old["automation.on_install_done_action"] != "shutdown"
                    and updates.get("automation.on_install_done_action") == "shutdown"
                )
                scope_adjusted = bool(_RETRY_SCOPE_KEYS & updates.keys()) and (
                    bool(old["automation.retry_failed"]) or retry_turned_on
                )
                auto_sync_turned_on = (
                    not bool(old["media.auto_sync_enabled"])
                    and updates.get("media.auto_sync_enabled") is True
                )
                if (
                    retry_turned_on
                    or shutdown_turned_on
                    or scope_adjusted
                    or auto_sync_turned_on
                ) and not bool(confirmed):
                    raise ApiError(
                        400,
                        "TSB_CONFIRM_REQUIRED",
                        "开启失败任务自动重试 / 调整重试范围 / 开启自动关机 / 开启定时相册同步为危险操作，须二次确认（confirmed=true）",
                    )
                write_settings(conn, updates)
                if retry_turned_on:
                    # 记录策略生效快照时间：早于该时间的历史 failed 任务不自动回放
                    write_settings(conn, {"automation.retry_snapshot_at": int(time.time())})
                new_values = self._read(conn)
            finally:
                conn.close()
            if (
                "bt.global_download_limit" in updates
                or "bt.global_upload_limit" in updates
            ):
                applier = getattr(self.engine, "set_global_limits", None)
                if callable(applier):
                    try:
                        applier(
                            int(new_values["bt.global_download_limit"]),
                            int(new_values["bt.global_upload_limit"]),
                        )
                    except EngineError as cause:
                        conn = self._connect()
                        try:
                            write_settings(
                                conn,
                                {
                                    "bt.global_download_limit": old["bt.global_download_limit"],
                                    "bt.global_upload_limit": old["bt.global_upload_limit"],
                                },
                            )
                        finally:
                            conn.close()
                        raise ApiError(
                            503, "TSB_ENGINE_ERROR", f"应用全局限速失败：{cause}"
                        ) from cause
            if (
                "bt.extra_trackers" in updates
                or "bt.auto_public_trackers" in updates
            ):
                applier = getattr(self.engine, "set_extra_trackers", None)
                if callable(applier):
                    try:
                        applier(
                            list(new_values["bt.extra_trackers"]),
                            bool(new_values["bt.auto_public_trackers"]),
                        )
                    except EngineError as cause:
                        raise ApiError(
                            503, "TSB_ENGINE_ERROR", f"应用公共 tracker 设置失败：{cause}"
                        ) from cause
            if "bt.max_active_seeds" in updates and self.tasks is not None:
                rebalancer = getattr(self.tasks, "rebalance_seeds", None)
                if callable(rebalancer):
                    rebalancer()
            if (
                "bt.max_active_downloads" in updates
                or "bt.slow_skip_hours" in updates
                or "bt.seed_ratio_limit" in updates
                or "bt.seed_time_limit_hours" in updates
            ) and self.tasks is not None:
                maintainer = getattr(self.tasks, "maintenance", None)
                if callable(maintainer):
                    try:
                        maintainer()
                    except Exception:
                        pass
        return {"settings": new_values, "changes": {"old": old, "new": new_values}}
