"""§S S1 SQLite 在线备份（docs/17 §S）。

职责（全部平台侧，只读源库；不提供任何在线覆盖/恢复入口，恢复为运维手工步骤，见 docs/06）：

- **在线备份**：用 `sqlite3.Connection.backup()`（SQLite 在线备份 API，WAL 安全、不阻塞写）
  把当前库备到独立目录；**不**用 `shutil.copy` 直接拷正在写的库文件。
- **写入即校验**：备份文件先落临时名，`PRAGMA integrity_check` 必须 `ok`，并读取
  `user_version` / `schema_migrations` 迁移数；校验失败只删除临时文件，**不替换、不破坏既有旧备份**。
- **双重轮转**：按 `keep_days`（文件 mtime）过期删除，另设数量上限 `max(keep_days*2, 14)`
  兜底防止一天内疯狂备份撑爆磁盘；只删自身命名规则的备份文件，目录内其他文件一律不动。
- **调度复用既有 5s tick 循环**（`_device_jobs_loop` → `run_scheduled`），不新起线程/ task；
  未到点立即返回（不扫目录、不统计）。
- **失败告警**复用既有 `NotificationService`，去重键 `db_backup:fail`，冷却可配
  `backup.alert_cooldown_minutes`。

安全边界（硬约束）：
- 备份源只有平台自己的 `app.db`；不触碰设备库、种子源与用户正式数据。
- 本模块**没有**「在线覆盖当前库 / restore」接口；恢复只能由运维按 docs/06 runbook 手工完成。
- 默认 `backup.enabled=false`；生产默认值保持关闭，是否开启待拍板。
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import Settings
from .db import connect, read_setting, write_settings
from .errors import ApiError

_logger = logging.getLogger("tsb.backups")

# 状态持久化在 settings 表（非 API 可编辑键）。
_STATE_KEY = "backup.state"

# 失败告警去重键（与 maintenance / observability 同口径复用 NotificationService）。
_DEDUP_KEY = "db_backup:fail"

# 备份文件名：`app-YYYYMMDD-HHMMSSZ.db`（UTC，避免本地时区歧义）。
_FILE_RE = re.compile(r"^app-\d{8}-\d{6}Z\.db$")

# 数量上限兜底下限：即使 keep_days 很小，也至少保留 14 份。
_MIN_KEEP_COUNT = 14

_DEFAULTS: dict[str, Any] = {
    "backup.enabled": False,
    "backup.interval_minutes": 1440,
    "backup.keep_days": 7,
    "backup.dir": "",
    "backup.alert_cooldown_minutes": 30,
}


def _now() -> int:
    return int(time.time())


def _file_name(now: int) -> str:
    dt = datetime.fromtimestamp(now, UTC)
    return f"app-{dt.strftime('%Y%m%d-%H%M%SZ')}.db"


class BackupService:
    """SQLite 在线备份：配置读取、在线备份、校验、双重轮转、状态回显。"""

    def __init__(self, settings: Settings, notifier: Any | None = None) -> None:
        self.settings = settings
        self.notifier = notifier
        self._lock = threading.RLock()
        # 进程内「一轮备份是否在途」；仅用于状态回显与防叠轮，不替代文件级原子性。
        self._running = False

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    # —— 配置读取与钳制 ——

    def _config(self, conn: sqlite3.Connection) -> dict[str, Any]:
        cfg: dict[str, Any] = {}
        for key, default in _DEFAULTS.items():
            raw = read_setting(conn, key)
            if raw is None:
                cfg[key] = default
            elif isinstance(default, bool):
                cfg[key] = bool(raw)
            elif isinstance(default, str):
                cfg[key] = str(raw or "").strip()
            else:
                try:
                    cfg[key] = int(raw)
                except (TypeError, ValueError):
                    cfg[key] = default
        cfg["backup.interval_minutes"] = max(5, min(10080, int(cfg["backup.interval_minutes"])))
        cfg["backup.keep_days"] = max(1, min(3650, int(cfg["backup.keep_days"])))
        cfg["backup.alert_cooldown_minutes"] = max(1, min(1440, int(cfg["backup.alert_cooldown_minutes"])))
        return cfg

    def get_config(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            return self._config(conn)
        finally:
            conn.close()

    # —— 目录 / 文件枚举 ——

    def _backup_dir(self, cfg: dict[str, Any]) -> Path:
        raw = str(cfg["backup.dir"] or "").strip()
        if raw:
            return Path(raw).expanduser().resolve(strict=False)
        # 未配置：默认当前库所在目录（config/）下的 `backups/`。
        return self.settings.db_path.parent / "backups"

    def _list_backups(self, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        directory = self._backup_dir(cfg)
        items: list[dict[str, Any]] = []
        if not directory.exists() or not directory.is_dir():
            return items
        try:
            names = os.listdir(directory)
        except OSError as exc:
            _logger.warning("备份目录列举失败 %s: %s", directory, exc)
            return items
        for name in names:
            if not _FILE_RE.fullmatch(name):
                continue
            path = directory / name
            if not path.is_file():
                continue
            try:
                stat = path.stat()
            except OSError as exc:
                _logger.warning("备份文件属性读取失败 %s: %s", name, exc)
                continue
            items.append({"file": name, "size_bytes": int(stat.st_size), "mtime": int(stat.st_mtime)})
        # 文件名带 UTC 时间戳，字典序即时间序；新→旧。
        items.sort(key=lambda item: item["file"], reverse=True)
        return items

    # —— 状态持久化 ——

    def _read_state(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            value = read_setting(conn, _STATE_KEY)
            return value if isinstance(value, dict) else {}
        finally:
            conn.close()

    def _write_state(self, state: dict[str, Any]) -> None:
        conn = self._connect()
        try:
            write_settings(conn, {_STATE_KEY: state})
        finally:
            conn.close()

    # —— 校验 ——

    def _inspect_backup(self, path: Path) -> dict[str, Any]:
        """只读打开备份文件：完整性 + 迁移数 + user_version；不修改库与文件。"""
        conn = sqlite3.connect(str(path))
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            integrity = str(row[0]) if row is not None else "no_result"
            migrations = int(conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0])
            user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
        return {"integrity": integrity, "migrations": migrations, "user_version": user_version}

    # —— 轮转 ——

    def _rotate(self, cfg: dict[str, Any], now: int) -> dict[str, Any]:
        keep_days = int(cfg["backup.keep_days"])
        keep_count = max(keep_days * 2, _MIN_KEEP_COUNT)
        cutoff = now - keep_days * 86400
        items = self._list_backups(cfg)
        directory = self._backup_dir(cfg)
        removed: list[str] = []
        for idx, item in enumerate(items):
            expired = item["mtime"] < cutoff
            over_capacity = idx >= keep_count
            if not expired and not over_capacity:
                continue
            path = directory / item["file"]
            try:
                path.unlink()
                removed.append(item["file"])
            except OSError as exc:
                _logger.warning("轮转删除旧备份失败 %s: %s", item["file"], exc)
        return {"removed": removed, "kept": len(items) - len(removed), "keep_count": keep_count}

    # —— 失败告警 ——

    def _notify_failure(
        self,
        cfg: dict[str, Any],
        message: str,
        detail: dict[str, Any] | None,
        trigger: str,
        actor: str,
    ) -> None:
        state = self._read_state()
        now = _now()
        cooldown_sec = int(cfg["backup.alert_cooldown_minutes"]) * 60
        last_sent = int(state.get("alert_sent_at") or 0)
        if last_sent and now - last_sent < cooldown_sec:
            return
        if self.notifier is not None:
            try:
                self.notifier.notify(
                    device_id="",
                    event_type="device_alert",
                    level="critical",
                    message=f"SQLite 在线备份失败：{message}",
                    detail={"alert_key": _DEDUP_KEY, "trigger": trigger, "actor": actor, **(detail or {})},
                    dedup_key=_DEDUP_KEY,
                )
            except Exception:  # 告警外发失败不影响主流程
                _logger.exception("备份失败告警外发异常（已吞掉）")
        state["alert_sent_at"] = now
        self._write_state(state)

    def _record_failure(
        self,
        cfg: dict[str, Any],
        message: str,
        inspection: dict[str, Any] | None,
        trigger: str,
        actor: str,
    ) -> None:
        state = self._read_state()
        state["last_error"] = message[:300]
        state["last_failed_at"] = _now()
        state["last_trigger"] = trigger
        state["last_actor"] = actor
        self._write_state(state)
        self._notify_failure(cfg, message, inspection, trigger, actor)

    # —— 主流程 ——

    def _do_backup(
        self, cfg: dict[str, Any], trigger: str, actor: str
    ) -> dict[str, Any]:
        started = time.monotonic()
        directory = self._backup_dir(cfg)
        directory.mkdir(parents=True, exist_ok=True)
        now = _now()
        final_name = _file_name(now)
        tmp_path = directory / f"{final_name}.tmp"
        final_path = directory / final_name

        src: sqlite3.Connection | None = None
        dst: sqlite3.Connection | None = None
        try:
            # 在线备份：src 持有的是 WAL 库，backup API 逐页复制，不阻塞业务写。
            src = connect(self.settings.db_path)
            dst = sqlite3.connect(str(tmp_path))
            src.backup(dst)
            dst.close()
            dst = None
            src.close()
            src = None

            inspection = self._inspect_backup(tmp_path)
            if inspection["integrity"] != "ok":
                # 校验失败：只删临时文件，不替换、不触碰既有旧备份。
                tmp_path.unlink(missing_ok=True)
                self._record_failure(
                    cfg,
                    f"完整性校验失败：{inspection['integrity']}",
                    inspection,
                    trigger,
                    actor,
                )
                return {
                    "ok": False,
                    "reason": "integrity_check_failed",
                    "integrity": inspection["integrity"],
                    "migrations": inspection["migrations"],
                }

            # 校验通过后原子替换，失败不得留下半截终态文件。
            os.replace(tmp_path, final_path)
            size_bytes = int(final_path.stat().st_size)
            rotation = self._rotate(cfg, now)
            duration_ms = int((time.monotonic() - started) * 1000)

            state = self._read_state()
            state.update(
                {
                    "last_success_at": now,
                    "last_file": final_name,
                    "last_size_bytes": size_bytes,
                    "last_integrity": "ok",
                    "last_migrations": inspection["migrations"],
                    "last_duration_ms": duration_ms,
                    "last_trigger": trigger,
                    "last_actor": actor,
                    "last_error": None,
                }
            )
            self._write_state(state)
            return {
                "ok": True,
                "file": final_name,
                "size_bytes": size_bytes,
                "integrity": "ok",
                "migrations": inspection["migrations"],
                "user_version": inspection["user_version"],
                "duration_ms": duration_ms,
                "removed": rotation["removed"],
            }
        except Exception as exc:  # 备份流程任意异常：清理临时文件，保留旧备份
            tmp_path.unlink(missing_ok=True)
            message = f"{type(exc).__name__}: {exc}"
            self._record_failure(cfg, message, None, trigger, actor)
            return {"ok": False, "reason": type(exc).__name__, "error": message}

    def run_backup(self, *, trigger: str = "scheduled", actor: str = "") -> dict[str, Any]:
        """执行一轮在线备份（手动 / 定时共用同一实现）。"""
        with self._lock:
            if self._running:
                return {"ok": False, "skipped": "in_progress"}
            self._running = True
            try:
                conn = self._connect()
                try:
                    cfg = self._config(conn)
                finally:
                    conn.close()
                return self._do_backup(cfg, trigger, actor)
            finally:
                self._running = False

    def run_scheduled(self) -> dict[str, Any]:
        """后台 tick 入口（由 `_device_jobs_loop` 每 5s 调用）。

        门控口径：关闭 / 未到点立即返回，不扫目录、不统计文件；到点才进入备份流程。
        """
        conn = self._connect()
        try:
            cfg = self._config(conn)
            state = read_setting(conn, _STATE_KEY)
            if not isinstance(state, dict):
                state = {}
        finally:
            conn.close()

        if not cfg["backup.enabled"]:
            return {"skipped": "disabled"}
        last_success = int(state.get("last_success_at") or 0)
        interval_sec = int(cfg["backup.interval_minutes"]) * 60
        if last_success and _now() - last_success < interval_sec:
            return {"skipped": "not_due", "last_success_at": last_success}
        return self.run_backup(trigger="scheduled", actor="scheduled")

    # —— 只读回显 / 单文件校验 ——

    def status(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            cfg = self._config(conn)
            state = read_setting(conn, _STATE_KEY)
        finally:
            conn.close()
        if not isinstance(state, dict):
            state = {}
        items = self._list_backups(cfg)
        retained_bytes = sum(int(item["size_bytes"]) for item in items)
        last_success = int(state.get("last_success_at") or 0)
        next_run_at: int | None = None
        if cfg["backup.enabled"] and last_success:
            next_run_at = last_success + int(cfg["backup.interval_minutes"]) * 60
        configured_dir = str(cfg["backup.dir"] or "").strip()
        return {
            "enabled": bool(cfg["backup.enabled"]),
            "interval_minutes": int(cfg["backup.interval_minutes"]),
            "keep_days": int(cfg["backup.keep_days"]),
            "dir": configured_dir,
            "dir_display": configured_dir or "（默认：数据库所在目录 backups/）",
            "alert_cooldown_minutes": int(cfg["backup.alert_cooldown_minutes"]),
            "last_success_at": state.get("last_success_at"),
            "last_file": state.get("last_file"),
            "last_size_bytes": state.get("last_size_bytes"),
            "last_integrity": state.get("last_integrity"),
            "last_migrations": state.get("last_migrations"),
            "last_duration_ms": state.get("last_duration_ms"),
            "last_error": state.get("last_error"),
            "last_trigger": state.get("last_trigger"),
            "next_run_at": next_run_at,
            "retained_count": len(items),
            "retained_bytes": retained_bytes,
            "running": self._running,
            "config": {
                "interval_minutes": int(cfg["backup.interval_minutes"]),
                "keep_days": int(cfg["backup.keep_days"]),
                "alert_cooldown_minutes": int(cfg["backup.alert_cooldown_minutes"]),
            },
        }

    # —— 健康面板只读汇总（T3，不写 settings、不触发备份、不新增线程） ——

    def health_summary(self) -> dict[str, Any]:
        """只读备份健康状态，供 `/api/health-panel` 合并展示。

        口径（缺失数据给 null + note，不伪造）：
        - `disabled`：`backup.enabled=false`；
        - `failed`：最近一次尝试晚于最近成功（`last_failed_at > last_success_at`，
          含从未成功但有失败的情形）；
        - `stale`：有成功记录，但最近成功距今 > 2 × 备份间隔；
        - `ok`：启用、有成功记录且在 2 × 间隔内；
        - 启用但从未尝试成功（无 state）：`status=null`，字段 null + note。
        """
        conn = self._connect()
        try:
            cfg = self._config(conn)
            state = read_setting(conn, _STATE_KEY)
        finally:
            conn.close()
        if not isinstance(state, dict):
            state = {}

        enabled = bool(cfg["backup.enabled"])
        interval_sec = int(cfg["backup.interval_minutes"]) * 60
        last_success = int(state.get("last_success_at") or 0)
        last_failed = int(state.get("last_failed_at") or 0)
        last_success_at = state.get("last_success_at")
        last_size = state.get("last_size_bytes")
        last_integrity = state.get("last_integrity")
        retained = len(self._list_backups(cfg))

        if not enabled:
            status: str | None = "disabled"
            note = "备份未开启"
        elif last_failed > last_success:
            status = "failed"
            note = str(state.get("last_error") or "最近一次备份失败")
        elif last_success == 0:
            status = None
            note = "已开启，尚未完成首轮备份"
        elif _now() - last_success > 2 * interval_sec:
            status = "stale"
            note = "已超过 2 个备份周期没有成功备份"
        else:
            status = "ok"
            note = "备份正常"

        last_age_sec = (_now() - last_success) if last_success else None
        return {
            "enabled": enabled,
            "last_success_at": last_success_at,
            "last_age_sec": last_age_sec,
            "last_size_bytes": last_size,
            "last_integrity": last_integrity,
            "status": status,
            "retention_kept": retained,
            "note": note,
        }

    def verify(self, name: str) -> dict[str, Any]:
        """对既有备份文件做只读校验（integrity_check + 迁移数）；不改库、不改文件、不删。"""
        if not _FILE_RE.fullmatch(name):
            raise ApiError(400, "TSB_INVALID_REQUEST", "备份文件名非法：仅允许 app-YYYYMMDD-HHMMSSZ.db")
        conn = self._connect()
        try:
            cfg = self._config(conn)
        finally:
            conn.close()
        directory = self._backup_dir(cfg).resolve(strict=False)
        candidate = (directory / name).resolve(strict=False)
        # 拒绝 `..` / 绝对路径等穿越到备份目录之外的目标。
        if candidate.parent != directory:
            raise ApiError(400, "TSB_INVALID_REQUEST", "备份路径越界")
        if not candidate.is_file():
            raise ApiError(404, "TSB_BACKUP_NOT_FOUND", "备份文件不存在")
        inspection = self._inspect_backup(candidate)
        return {
            "file": name,
            "size_bytes": int(candidate.stat().st_size),
            **inspection,
            "ok": inspection["integrity"] == "ok",
        }
