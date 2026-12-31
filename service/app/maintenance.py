"""F3 定时维护与存储巡检（docs/17 §F F3）。

职责（全部平台侧，只读优先；不触碰设备、不删除用户正式数据/种子源）：

- **暂存产物清理扫描器**：仅扫描白名单平台暂存目录中的终态/过期临时产物，
  支持 dry-run 只读预演（候选/字节/跳过原因）；执行模式须后端二次确认门禁，
  写审计事件；路径越界、符号链接、非白名单路径一律拒绝并记录跳过原因。
- **存储 / 离线巡检**：基于最近心跳快照与在线状态做只读判定；阈值默认关闭或保守，
  告警复用既有通知框架（`NotificationService`）与去重键 / 冷却窗口，状态持久化在
  settings `maintenance.inspect.state`，避免冷却窗口内重复落库 / 刷屏。

安全边界（硬约束）：
- 白名单根目录仅 `data/convert/<job>/`（转换产物）与 `cache/`（残留临时文件）；
  种子源数据 `data/<btih>/`、上传/下载中转 `state/transfers/`、发布产物 `exports/`、
  做种状态 `state/*.fastresume`、配置 `config/` 一律不扫描、不删除。
- 扫描结果只删白名单内、命中终态 + 过期判定的普通文件；符号链接、目录越界拒绝。
- 默认 `cleanup_enabled=false`、`dry_run=true`、存储/离线巡检默认关闭；真实删除开关
  须管理员显式开启并经过确认门禁。
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .config import Settings
from .db import connect, read_setting, write_settings
from .errors import ApiError

_logger = logging.getLogger("tsb.maintenance")

# —— 白名单范围（新增可清理范围必须在此登记并补安全测试）——
SCOPE_CONVERT_PRODUCTS = "convert_products"
SCOPE_CACHE_TEMP = "cache_temp"
CLEANUP_SCOPES: tuple[str, ...] = (SCOPE_CONVERT_PRODUCTS, SCOPE_CACHE_TEMP)

# 白名单根目录（相对 data_root）。
_SCOPE_ROOTS: dict[str, tuple[str, ...]] = {
    SCOPE_CONVERT_PRODUCTS: ("data", "convert"),
    SCOPE_CACHE_TEMP: ("cache",),
}

# 缓存残留临时文件命名口径（catalog.py 写 `.tmp-<name>-<uuid>`；常规兜底 `.tmp`/`.part`）。
_TEMP_PREFIX = ".tmp-"
_TEMP_SUFFIXES = (".tmp", ".part")

# 下载 job 终态（与 device_download_jobs CHECK 约束对齐）。
_TERMINAL_JOB_STATES = {"done", "failed"}

# 单次报告落库的条目上限（摘要计数不截断；明细仅留前 N 条供前端展示）。
_MAX_REPORT_ITEMS = 200

# 巡检状态在 settings 中的键（非 API 可编辑键）。
_INSPECT_STATE_KEY = "maintenance.inspect.state"
_LAST_RUN_KEY = "maintenance.last_run"

_DEFAULTS: dict[str, Any] = {
    "maintenance.cleanup_enabled": False,
    "maintenance.dry_run": True,
    "maintenance.retention_days": 14,
    "maintenance.cleanup_scopes": [SCOPE_CONVERT_PRODUCTS],
    "maintenance.storage_enabled": False,
    "maintenance.storage_free_mb": 2048,
    "maintenance.storage_free_pct": 10,
    "maintenance.offline_enabled": False,
    "maintenance.offline_after_sec": 90,
    "maintenance.alert_cooldown_minutes": 30,
}


def _now() -> int:
    return int(time.time())


def _is_temp_file(name: str) -> bool:
    return name.startswith(_TEMP_PREFIX) or name.endswith(_TEMP_SUFFIXES)


class MaintenanceService:
    """定时维护：清理扫描 + 存储/离线巡检；设置读取自 settings 表。"""

    def __init__(self, settings: Settings, notifier: Any | None = None) -> None:
        self.settings = settings
        self.notifier = notifier
        self._lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    # —— 配置读取与校验 ——

    def _config(self, conn: sqlite3.Connection) -> dict[str, Any]:
        cfg: dict[str, Any] = {}
        for key, default in _DEFAULTS.items():
            raw = read_setting(conn, key)
            if raw is None:
                cfg[key] = default
            elif isinstance(default, bool):
                cfg[key] = bool(raw)
            elif isinstance(default, list):
                cfg[key] = [str(i).strip() for i in raw] if isinstance(raw, (list, tuple)) else []
            elif isinstance(default, float):
                try:
                    cfg[key] = float(raw)
                except (TypeError, ValueError):
                    cfg[key] = default
            else:
                try:
                    cfg[key] = int(raw)
                except (TypeError, ValueError):
                    cfg[key] = default
        # 边界收敛（与 settings.py 范围一致）。
        cfg["maintenance.retention_days"] = max(1, min(3650, int(cfg["maintenance.retention_days"])))
        cfg["maintenance.storage_free_mb"] = max(0, min(10**6, int(cfg["maintenance.storage_free_mb"])))
        cfg["maintenance.storage_free_pct"] = max(0, min(100, int(cfg["maintenance.storage_free_pct"])))
        cfg["maintenance.offline_after_sec"] = max(30, min(3600, int(cfg["maintenance.offline_after_sec"])))
        cfg["maintenance.alert_cooldown_minutes"] = max(1, min(1440, int(cfg["maintenance.alert_cooldown_minutes"])))
        scopes = [s for s in cfg["maintenance.cleanup_scopes"] if s in CLEANUP_SCOPES]
        cfg["maintenance.cleanup_scopes"] = scopes
        return cfg

    def get_config(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            return self._config(conn)
        finally:
            conn.close()

    # —— 清理扫描 ——

    def _whitelist_root(self, scope: str) -> Path:
        rel = Path(*_SCOPE_ROOTS[scope])
        return (self.settings.data_root / rel).resolve(strict=False)

    def _job_terminal(self, conn: sqlite3.Connection, job_id: int) -> str:
        """返回 job 终态判定：terminal / active / missing。"""
        row = conn.execute(
            "SELECT state FROM device_download_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return "missing"
        return "terminal" if str(row["state"]) in _TERMINAL_JOB_STATES else "active"

    def _scan_scope(
        self, conn: sqlite3.Connection, scope: str, cutoff: int, now: int
    ) -> list[dict[str, Any]]:
        root = self._whitelist_root(scope)
        items: list[dict[str, Any]] = []
        if not root.exists() or not root.is_dir():
            return items
        data_root = self.settings.data_root.resolve(strict=False)
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                path = Path(dirpath) / name
                try:
                    lexical_rel = path.relative_to(data_root)
                except ValueError:
                    items.append(self._skip_item(scope, path, data_root, "out_of_root"))
                    continue
                # 符号链接一律拒绝（不跟随、不删除）；相对路径按链接本身记录，不解析到目标。
                if path.is_symlink():
                    items.append(
                        {
                            "rel_path": lexical_rel.as_posix(),
                            "scope": scope,
                            "size_bytes": 0,
                            "mtime": 0,
                            "job_id": None,
                            "status": "skipped",
                            "reason": "symlink",
                        }
                    )
                    continue
                try:
                    resolved = path.resolve(strict=False)
                    rel = resolved.relative_to(data_root)
                except ValueError:
                    items.append(self._skip_item(scope, path, data_root, "out_of_root"))
                    continue
                if not path.is_file():
                    items.append(self._skip_item(scope, path, data_root, "not_regular_file"))
                    continue
                try:
                    mtime = int(path.stat().st_mtime)
                    size = int(path.stat().st_size)
                except OSError as exc:
                    _logger.warning("维护扫描读取属性失败 %s: %s", rel, exc)
                    items.append(self._skip_item(scope, path, data_root, "stat_failed"))
                    continue

                reason: str | None = None
                job_id: int | None = None
                if scope == SCOPE_CONVERT_PRODUCTS:
                    parent = path.parent.resolve().relative_to(root)
                    job_text = parent.parts[0] if parent.parts else ""
                    if not job_text.isdigit():
                        reason = "not_convert_job_dir"
                    else:
                        job_id = int(job_text)
                        verdict = self._job_terminal(conn, job_id)
                        if verdict == "missing":
                            reason = "job_record_missing"
                        elif verdict == "active":
                            reason = "job_in_progress"
                elif scope == SCOPE_CACHE_TEMP and not _is_temp_file(name):
                    reason = "not_temp_file"

                if reason is None and mtime > cutoff:
                    reason = "within_retention"

                items.append(
                    {
                        "rel_path": rel.as_posix(),
                        "scope": scope,
                        "size_bytes": size,
                        "mtime": mtime,
                        "job_id": job_id,
                        "status": "eligible" if reason is None else "skipped",
                        "reason": reason or "eligible",
                    }
                )
        return items

    @staticmethod
    def _skip_item(
        scope: str, path: Path, data_root: Path, reason: str
    ) -> dict[str, Any]:
        try:
            rel = path.relative_to(data_root).as_posix()
        except ValueError:
            rel = path.name
        return {
            "rel_path": rel,
            "scope": scope,
            "size_bytes": 0,
            "mtime": 0,
            "job_id": None,
            "status": "skipped",
            "reason": reason,
        }

    def _collect(self, conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], int, list[str]]:
        cfg = self._config(conn)
        scopes = cfg["maintenance.cleanup_scopes"]
        retention_days = int(cfg["maintenance.retention_days"])
        now = _now()
        cutoff = now - retention_days * 86400
        items: list[dict[str, Any]] = []
        for scope in scopes:
            items.extend(self._scan_scope(conn, scope, cutoff, now))
        return items, retention_days, scopes

    def scan(self, *, dry_run: bool | None = None) -> dict[str, Any]:
        """只读扫描：返回候选与跳过原因；不删除任何文件。"""
        conn = self._connect()
        try:
            items, retention_days, scopes = self._collect(conn)
            cfg = self._config(conn)
        finally:
            conn.close()

        eligible = [i for i in items if i["status"] == "eligible"]
        skipped = [i for i in items if i["status"] == "skipped"]
        report = {
            "mode": "dry_run" if dry_run is None or dry_run else "execute",
            "enabled": bool(cfg["maintenance.cleanup_enabled"]),
            "dry_run": bool(cfg["maintenance.dry_run"]),
            "retention_days": retention_days,
            "scopes": scopes,
            "cutoff_at": _now() - retention_days * 86400,
            "generated_at": _now(),
            "items": items[:_MAX_REPORT_ITEMS],
            "summary": {
                "scanned": len(items),
                "eligible": len(eligible),
                "skipped": len(skipped),
                "bytes_eligible": sum(int(i["size_bytes"]) for i in eligible),
                "bytes_skipped": sum(int(i["size_bytes"]) for i in skipped),
            },
        }
        return report

    def _delete_eligible(self, items: list[dict[str, Any]]) -> dict[str, int]:
        deleted = 0
        bytes_freed = 0
        data_root = self.settings.data_root.resolve(strict=False)
        removed_dirs: set[Path] = set()
        for item in items:
            if item["status"] != "eligible":
                continue
            path = (data_root / item["rel_path"]).resolve(strict=False)
            # 删除前再次复核：白名单内、普通文件、非符号链接。
            try:
                rel = path.relative_to(data_root)
            except ValueError:
                _logger.warning("拒绝删除越界路径：%s", item["rel_path"])
                continue
            if path.is_symlink() or not path.is_file():
                continue
            scope_ok = any(
                tuple(rel.parts[: len(_SCOPE_ROOTS[s])]) == tuple(_SCOPE_ROOTS[s])
                for s in CLEANUP_SCOPES
            )
            if not scope_ok:
                _logger.warning("拒绝删除非白名单路径：%s", rel.as_posix())
                continue
            try:
                size = int(path.stat().st_size)
                path.unlink()
                deleted += 1
                bytes_freed += size
                removed_dirs.add(path.parent)
            except OSError as exc:
                _logger.warning("删除临时产物失败 %s: %s", rel.as_posix(), exc)
        # 仅清理转换产物下变空的目录；空目录移除不影响在途任务（文件已终态过期）。
        for directory in sorted(removed_dirs, key=lambda p: len(p.parts), reverse=True):
            try:
                if directory.is_dir() and not any(directory.iterdir()):
                    directory.rmdir()
            except OSError:
                continue
        return {"deleted": deleted, "bytes_freed": bytes_freed}

    def run_cleanup(
        self, *, dry_run: bool | None = None, confirmed: bool = False, actor: str = ""
    ) -> dict[str, Any]:
        """执行一轮清理。

        - dry_run：只出预演报告，不删文件；缺省取设置 `maintenance.dry_run`。
        - 执行模式（非 dry-run）必须 `confirmed=True`，否则 400 `TSB_CONFIRM_REQUIRED`。
        """
        cfg = self.get_config()
        effective_dry_run = bool(cfg["maintenance.dry_run"]) if dry_run is None else bool(dry_run)
        conn = self._connect()
        try:
            full_items, retention_days, scopes = self._collect(conn)
        finally:
            conn.close()
        eligible = [i for i in full_items if i["status"] == "eligible"]
        skipped = [i for i in full_items if i["status"] == "skipped"]
        summary: dict[str, int] = {
            "scanned": len(full_items),
            "eligible": len(eligible),
            "skipped": len(skipped),
            "bytes_eligible": sum(int(i["size_bytes"]) for i in eligible),
            "bytes_skipped": sum(int(i["size_bytes"]) for i in skipped),
        }
        report = {
            "mode": "dry_run" if effective_dry_run else "execute",
            "enabled": bool(cfg["maintenance.cleanup_enabled"]),
            "dry_run": bool(cfg["maintenance.dry_run"]),
            "retention_days": retention_days,
            "scopes": scopes,
            "cutoff_at": _now() - retention_days * 86400,
            "generated_at": _now(),
            "items": full_items[:_MAX_REPORT_ITEMS],
            "summary": summary,
        }

        deletion: dict[str, int] = {"deleted": 0, "bytes_freed": 0}
        if not effective_dry_run:
            if not confirmed:
                raise ApiError(
                    400,
                    "TSB_CONFIRM_REQUIRED",
                    "真实清理为危险操作，须二次确认（confirmed=true）；dry-run 预演无需确认",
                )
            deletion = self._delete_eligible(full_items)

        now = _now()
        last_run = {
            "started_at": now,
            "finished_at": now,
            "actor": actor or "scheduled",
            "mode": "dry_run" if effective_dry_run else "execute",
            "dry_run": effective_dry_run,
            "scopes": cfg["maintenance.cleanup_scopes"],
            "retention_days": cfg["maintenance.retention_days"],
            "summary": {
                **summary,
                "deleted": deletion["deleted"],
                "bytes_freed": deletion["bytes_freed"],
            },
        }
        conn = self._connect()
        try:
            write_settings(conn, {_LAST_RUN_KEY: last_run})
        finally:
            conn.close()
        report["last_run"] = last_run
        report["deletion"] = deletion
        return report

    def last_run(self) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            value = read_setting(conn, _LAST_RUN_KEY)
            return value if isinstance(value, dict) else None
        finally:
            conn.close()

    # —— 存储 / 离线巡检 ——

    def _latest_snapshot(self, conn: sqlite3.Connection, device_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT sd_free, sd_total, sd_mounted, captured_at FROM device_storage_snapshots"
            " WHERE device_id = ? ORDER BY captured_at DESC LIMIT 1",
            (device_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "sd_free": int(row["sd_free"]) if row["sd_free"] is not None else None,
            "sd_total": int(row["sd_total"]) if row["sd_total"] is not None else None,
            "sd_mounted": int(row["sd_mounted"]) if row["sd_mounted"] is not None else None,
            "captured_at": int(row["captured_at"]),
        }

    def _evaluate_inspection(
        self, conn: sqlite3.Connection, cfg: dict[str, Any]
    ) -> dict[str, dict[str, Any]]:
        issues: dict[str, dict[str, Any]] = {}
        devices = conn.execute("SELECT device_id, status, last_seen_at, machine_state FROM devices").fetchall()
        now = _now()
        offline_after = int(cfg["maintenance.offline_after_sec"])
        storage_mb = int(cfg["maintenance.storage_free_mb"])
        storage_pct = int(cfg["maintenance.storage_free_pct"])
        threshold_bytes = storage_mb * 1024 * 1024

        for dev in devices:
            device_id = str(dev["device_id"])
            last_seen = int(dev["last_seen_at"] or 0)
            age_sec = now - last_seen if last_seen else None
            offline = str(dev["status"]) == "offline" or (
                cfg["maintenance.offline_enabled"]
                and age_sec is not None
                and age_sec > offline_after
            )
            if cfg["maintenance.offline_enabled"] and offline:
                issues[f"maintenance:offline:{device_id}"] = {
                    "type": "maintenance_offline",
                    "level": "warning",
                    "message": "设备离线（心跳超时，维护巡检）",
                    "detail": {
                        "device_id": device_id,
                        "machine_state": str(dev["machine_state"] or "unknown"),
                        "last_seen_at": last_seen or None,
                        "age_sec": age_sec,
                    },
                    "device_id": device_id,
                }

            snap = self._latest_snapshot(conn, device_id)
            if snap is None:
                continue
            free = snap["sd_free"]
            total = snap["sd_total"]
            mounted = snap["sd_mounted"]
            if not cfg["maintenance.storage_enabled"]:
                continue
            if free is None:
                continue
            low = False
            reasons: list[str] = []
            if mounted == 0:
                issues[f"maintenance:storage:{device_id}"] = {
                    "type": "maintenance_storage_unmounted",
                    "level": "warning",
                    "message": "SD 卡未挂载（维护巡检）",
                    "detail": {"device_id": device_id, **snap},
                    "device_id": device_id,
                }
                continue
            if storage_mb > 0 and free < threshold_bytes:
                low = True
                reasons.append(f"剩余 {free / 1024**3:.1f} GiB 低于 {storage_mb} MiB 阈值")
            if storage_pct > 0 and total and total > 0:
                pct = free / total * 100
                if pct < storage_pct:
                    low = True
                    reasons.append(f"剩余 {pct:.1f}% 低于 {storage_pct}% 阈值")
            if low:
                level = "critical" if total and free / total < 0.1 else "warning"
                issues[f"maintenance:storage:{device_id}"] = {
                    "type": "maintenance_storage_low",
                    "level": level,
                    "message": "SD 剩余空间偏低（维护巡检）：" + "；".join(reasons),
                    "detail": {"device_id": device_id, **snap},
                    "device_id": device_id,
                }
        return issues

    def evaluate_inspection(self) -> dict[str, Any]:
        """执行一轮存储/离线巡检；按冷却/去重复用通知框架外发，返回巡检摘要。"""
        with self._lock:
            conn = self._connect()
            try:
                cfg = self._config(conn)
                prev_state = read_setting(conn, _INSPECT_STATE_KEY)
                if not isinstance(prev_state, dict):
                    prev_state = {}
                prev_active_raw = prev_state.get("active")
                prev_active = prev_active_raw if isinstance(prev_active_raw, dict) else {}
                sent_raw = prev_state.get("sent")
                sent = sent_raw if isinstance(sent_raw, dict) else {}
                issues = self._evaluate_inspection(conn, cfg)
            finally:
                conn.close()

            now = _now()
            cooldown_min = int(cfg["maintenance.alert_cooldown_minutes"])
            new_sent = dict(sent)
            notifications: list[dict[str, Any]] = []

            for key, issue in issues.items():
                prior = prev_active.get(key)
                transition: str | None = None
                if not isinstance(prior, dict):
                    transition = "triggered"
                elif (
                    str(prior.get("type") or "") != str(issue.get("type") or "")
                    or str(prior.get("level") or "") != str(issue.get("level") or "")
                ):
                    transition = "changed"
                else:
                    last_sent = int(sent.get(key) or 0)
                    if last_sent > 0 and now - last_sent >= cooldown_min * 60:
                        transition = "reminder"
                if transition is None:
                    continue
                last_sent = int(sent.get(key) or 0)
                if last_sent > 0 and now - last_sent < cooldown_min * 60:
                    continue
                if self.notifier is not None:
                    event = self.notifier.notify(
                        device_id=str(issue.get("device_id") or ""),
                        event_type="device_alert",
                        level=str(issue.get("level") or "warning"),
                        message=str(issue.get("message") or key),
                        detail={"alert_key": key, "alert_type": issue.get("type"), **issue.get("detail", {})},
                        dedup_key=key,
                    )
                    notifications.append(
                        {"key": key, "delivery": str(event.get("delivery") or "pending")}
                    )
                new_sent[key] = now

            for key in list(prev_active):
                if key not in issues:
                    new_sent.pop(key, None)

            active_out: dict[str, Any] = {}
            for key, issue in issues.items():
                active_out[key] = {
                    "type": issue.get("type"),
                    "level": issue.get("level"),
                    "message": issue.get("message"),
                    "detail": issue.get("detail") or {},
                    "device_id": issue.get("device_id"),
                }

            state = {"active": active_out, "sent": new_sent, "last_check": now}
            conn = self._connect()
            try:
                write_settings(conn, {_INSPECT_STATE_KEY: state})
            finally:
                conn.close()

            return {
                "checked_at": now,
                "active_count": len(active_out),
                "active": active_out,
                "notifications": notifications,
                "thresholds": {
                    "storage_enabled": bool(cfg["maintenance.storage_enabled"]),
                    "storage_free_mb": int(cfg["maintenance.storage_free_mb"]),
                    "storage_free_pct": int(cfg["maintenance.storage_free_pct"]),
                    "offline_enabled": bool(cfg["maintenance.offline_enabled"]),
                    "offline_after_sec": int(cfg["maintenance.offline_after_sec"]),
                    "cooldown_minutes": cooldown_min,
                },
            }

    def inspection_status(self) -> dict[str, Any]:
        """只读巡检状态：不触发评估；返回最近一次结果与阈值。"""
        conn = self._connect()
        try:
            cfg = self._config(conn)
            state = read_setting(conn, _INSPECT_STATE_KEY)
            if not isinstance(state, dict):
                state = {}
            devices: list[dict[str, Any]] = []
            rows = conn.execute(
                "SELECT device_id, status, last_seen_at, machine_state FROM devices"
            ).fetchall()
            now = _now()
            for dev in rows:
                device_id = str(dev["device_id"])
                snap = self._latest_snapshot(conn, device_id)
                last_seen = int(dev["last_seen_at"] or 0)
                age_sec = now - last_seen if last_seen else None
                devices.append(
                    {
                        "device_id": device_id,
                        "status": str(dev["status"]),
                        "machine_state": str(dev["machine_state"] or "unknown"),
                        "last_seen_at": last_seen or None,
                        "age_sec": age_sec,
                        "snapshot": snap,
                    }
                )
        finally:
            conn.close()
        return {
            "last_check": state.get("last_check"),
            "active": state.get("active") if isinstance(state.get("active"), dict) else {},
            "active_count": len(state.get("active") or {}) if isinstance(state.get("active"), dict) else 0,
            "devices": devices,
            "thresholds": {
                "storage_enabled": bool(cfg["maintenance.storage_enabled"]),
                "storage_free_mb": int(cfg["maintenance.storage_free_mb"]),
                "storage_free_pct": int(cfg["maintenance.storage_free_pct"]),
                "offline_enabled": bool(cfg["maintenance.offline_enabled"]),
                "offline_after_sec": int(cfg["maintenance.offline_after_sec"]),
                "cooldown_minutes": int(cfg["maintenance.alert_cooldown_minutes"]),
            },
        }

    def status(self) -> dict[str, Any]:
        """维护面板只读状态：最近清理执行 + 巡检状态 + 配置（脱敏回显）。"""
        return {
            "config": self.get_config(),
            "last_cleanup": self.last_run(),
            "inspection": self.inspection_status(),
        }

    def run_scheduled(self) -> dict[str, Any]:
        """后台 tick 入口（由 `_device_jobs_loop` 每轮调用）。

        门控口径：
        - 清理仅在 `maintenance.cleanup_enabled` 开启时进入；后台 tick 不持有前端二次确认，
          因此定时清理强制 dry-run 预演（只刷新候选摘要与 `maintenance.last_run`，不删除文件）。
          真实删除只能经手动 `POST /api/maintenance/cleanup/run`（`confirmed=true`）门禁完成。
        - 巡检仅在 `maintenance.storage_enabled` / `maintenance.offline_enabled` 任一开启时
          进入；双关时跳过评估，避免每轮无意义读写 settings 巡检状态。
        """
        cfg = self.get_config()
        cleanup_result: dict[str, Any] | None = None
        if cfg["maintenance.cleanup_enabled"]:
            cleanup_result = self.run_cleanup(dry_run=True, actor="scheduled")
        inspection_result: dict[str, Any] | None = None
        if cfg["maintenance.storage_enabled"] or cfg["maintenance.offline_enabled"]:
            inspection_result = self.evaluate_inspection()
        return {"cleanup": cleanup_result, "inspection": inspection_result}
