"""任务编排（M1：S4 最小）：magnet 添加、去重、状态同步、暂停/恢复/重校验/删除与重启恢复。

DB 为唯一真源（`tasks` 表），实时状态从注入的 `TorrentEngine` 轮询并回写；数据目录为
`<data-root>/data/<btih>/`，以相对数据根路径 `data/<btih>` 记录在 `tasks.save_path`。
"""

# ruff: noqa: SIM118 —— 这里的 row 是 sqlite3.Row，列名判断必须用 row.keys()，不能用 `key in row`
from __future__ import annotations

import base64
import binascii
import json
import re
import shutil
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .config import Settings
from .db import connect, read_setting
from .engine import EngineError, TorrentEngine, TorrentSnapshot
from .errors import ApiError

_HEX40 = re.compile(r"^[0-9a-fA-F]{40}$")
_BASE32 = re.compile(r"^[A-Za-z2-7]{32}$")
_MAGNET_BTIH = re.compile(r"(?:^|[?&])xt=urn:btih:([A-Za-z0-9]{32,40})", re.IGNORECASE)
_TITLE_MAX = 512
_LIMIT_MAX = 10 * 1024 * 1024 * 1024
_ACTIVE_DOWNLOAD_STATES = ("fetching_metadata", "downloading", "checking")


def parse_btih_token(raw: str) -> str | None:
    """解析 40 位 hex 或 32 位 base32 infohash 为 40 位小写 hex。"""
    if not isinstance(raw, str):
        return None
    if len(raw) == 40 and _HEX40.match(raw):
        return raw.lower()
    if len(raw) == 32 and _BASE32.match(raw):
        try:
            return base64.b32decode(raw.upper()).hex()
        except (binascii.Error, ValueError):
            return None
    return None


def parse_btih(magnet: str) -> str | None:
    """从 magnet 提取并规范化 40 位小写 hex btih（支持 32 位 base32）。"""
    if not isinstance(magnet, str):
        return None
    trimmed = magnet.strip()
    if not trimmed.lower().startswith("magnet:?"):
        return None
    match = _MAGNET_BTIH.search(trimmed)
    if match is None:
        return None
    return parse_btih_token(match.group(1))


def _now() -> int:
    return int(time.time())


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


_PRIORITY_VALUES = {"low": 0, "normal": 1, "high": 2}
_SIZE_TEXT_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(TB|GB|MB|KB|B)\s*$", re.IGNORECASE)
_SIZE_MULT = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}


def _parse_size_text(text: str | None) -> int | None:
    if not isinstance(text, str):
        return None
    match = _SIZE_TEXT_RE.match(text)
    if match is None:
        return None
    return max(0, int(float(match.group(1).replace(",", ".")) * _SIZE_MULT[match.group(2).upper()]))


def parse_priority(value: Any) -> int:
    """任务优先级：0 低 / 1 普通 / 2 高（也接受 low/normal/high 字符串）。"""
    if isinstance(value, bool):
        raise ApiError(400, "TSB_INVALID_REQUEST", "priority 须为 0~2 或 low/normal/high")
    if isinstance(value, int):
        if value not in (0, 1, 2):
            raise ApiError(400, "TSB_INVALID_REQUEST", "priority 须为 0~2（0 低 / 1 普通 / 2 高）")
        return value
    if isinstance(value, str):
        key = value.strip().lower()
        if key in _PRIORITY_VALUES:
            return _PRIORITY_VALUES[key]
        if key.isdigit() and int(key) in (0, 1, 2):
            return int(key)
    raise ApiError(400, "TSB_INVALID_REQUEST", "priority 须为 0~2 或 low/normal/high")


def _validate_selected_file(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ApiError(400, "TSB_INVALID_REQUEST", "selected_file 须为字符串")
    value = raw.strip()
    if not value:
        return None
    if len(value) > 1024 or value.startswith("/") or "\\" in value or "\x00" in value:
        raise ApiError(400, "TSB_INVALID_REQUEST", "selected_file 须为种子内相对路径")
    parts = [part for part in value.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts) or not parts:
        raise ApiError(400, "TSB_INVALID_REQUEST", "selected_file 不能包含 ..")
    return "/".join(parts)


class TaskService:
    def __init__(self, settings: Settings, engine: TorrentEngine) -> None:
        self.settings = settings
        self.engine = engine

    # —— 基础查询 ——

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    def _ensure_settings_seed(self, conn: sqlite3.Connection) -> None:
        # 正常情况下 lifespan 已种子化；单测直接构造服务时兜底。
        if read_setting(conn, "bt.seed_after_download") is None:
            from .db import seed_settings

            seed_settings(conn, self.settings)

    def _seed_limit(self, conn: sqlite3.Connection) -> int:
        raw = read_setting(conn, "bt.max_active_seeds")
        try:
            value = int(raw) if raw is not None else 0
        except (TypeError, ValueError):
            value = 0
        return max(0, value)

    def _seed_ratio_limit(self, conn: sqlite3.Connection) -> float:
        raw = read_setting(conn, "bt.seed_ratio_limit")
        try:
            value = float(raw) if raw is not None else 0.0
        except (TypeError, ValueError):
            value = 0.0
        return max(0.0, value)

    def _seed_time_limit_hours(self, conn: sqlite3.Connection) -> int:
        raw = read_setting(conn, "bt.seed_time_limit_hours")
        try:
            value = int(raw) if raw is not None else 0
        except (TypeError, ValueError):
            value = 0
        return max(0, value)

    def _rebalance_seeds(self, conn: sqlite3.Connection) -> dict[str, int]:
        """做种槽位与生命周期仲裁。

        - 超出来自 bt.max_active_seeds 的做种任务暂停并标记 auto_paused_reason='seed_slot'；
        - 达到 bt.seed_ratio_limit / bt.seed_time_limit_hours 的做种任务自动暂停并标记
          auto_paused_reason='seed_lifecycle'（不会自动恢复，需手工恢复或调高阈值）；
        - 仅自动恢复 reason 为空或 'seed_slot' 的等待任务（慢任务跳过/低空间/生命周期不自动恢复）。
        """
        limit = self._seed_limit(conn)
        paused = 0
        resumed = 0
        lifecycle_paused = 0
        now = _now()
        ratio_limit = self._seed_ratio_limit(conn)
        time_limit_sec = self._seed_time_limit_hours(conn) * 3600
        rows = conn.execute(
            "SELECT * FROM tasks WHERE state = 'seeding' ORDER BY added_at ASC, id ASC"
        ).fetchall()
        survivors: list[sqlite3.Row] = []
        for item in rows:
            ratio = float(item["ratio"] or 0.0)
            since = item["seeding_since"] or item["completed_at"]
            timed_out = bool(time_limit_sec > 0 and since and now - int(since) >= time_limit_sec)
            if (ratio_limit > 0 and ratio >= ratio_limit) or timed_out:
                try:
                    self.engine.pause(str(item["btih"]))
                except Exception:
                    continue
                conn.execute(
                    "UPDATE tasks SET state = 'paused', auto_paused = 1, "
                    "auto_paused_reason = 'seed_lifecycle', updated_at = ? WHERE id = ?",
                    (now, int(item["id"])),
                )
                lifecycle_paused += 1
            else:
                survivors.append(item)
        if limit > 0:
            for item in survivors[limit:]:
                try:
                    self.engine.pause(str(item["btih"]))
                except Exception:
                    continue
                conn.execute(
                    "UPDATE tasks SET state = 'paused', auto_paused = 1, "
                    "auto_paused_reason = 'seed_slot', updated_at = ? WHERE id = ?",
                    (now, int(item["id"])),
                )
                paused += 1
        active_row = conn.execute(
            "SELECT COUNT(*) AS c FROM tasks WHERE state = 'seeding'"
        ).fetchone()
        active = int(active_row["c"] or 0)
        slots = 10**9 if limit <= 0 else max(0, limit - active)
        if slots > 0:
            query = (
                "SELECT id, btih FROM tasks WHERE state = 'paused' AND auto_paused = 1 "
                "AND (auto_paused_reason IS NULL OR auto_paused_reason = 'seed_slot') "
                "ORDER BY added_at ASC, id ASC"
            )
            params: tuple[Any, ...] = ()
            if limit > 0:
                query += " LIMIT ?"
                params = (slots,)
            for item in conn.execute(query, params).fetchall():
                try:
                    self.engine.resume(str(item["btih"]))
                except Exception:
                    continue
                conn.execute(
                    "UPDATE tasks SET state = 'seeding', auto_paused = 0, "
                    "auto_paused_reason = NULL, updated_at = ? WHERE id = ?",
                    (now, int(item["id"])),
                )
                resumed += 1
        return {
            "paused": paused,
            "resumed": resumed,
            "lifecycle_paused": lifecycle_paused,
            "active_seeds": active + resumed,
        }

    def rebalance_seeds(self) -> dict[str, int]:
        conn = self._connect()
        try:
            self._ensure_settings_seed(conn)
            return self._rebalance_seeds(conn)
        finally:
            conn.close()

    def _download_limit(self, conn: sqlite3.Connection) -> int:
        raw = read_setting(conn, "bt.max_active_downloads")
        try:
            value = int(raw) if raw is not None else 3
        except (TypeError, ValueError):
            value = 3
        return max(0, value)

    def _active_download_count(self, conn: sqlite3.Connection) -> int:
        # 导入已有数据做种（notes=import:...）走校验→做种路径，不占用下载并发槽位。
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM tasks WHERE state IN "
            "('fetching_metadata', 'downloading', 'checking') "
            "AND COALESCE(notes, '') NOT LIKE 'import:%' AND COALESCE(notes, '') NOT LIKE 'library:%'"
        ).fetchone()
        return int(row["c"] or 0)

    def _has_download_slot(self, conn: sqlite3.Connection) -> bool:
        limit = self._download_limit(conn)
        return limit <= 0 or self._active_download_count(conn) < limit

    def _min_free_bytes(self, conn: sqlite3.Connection) -> int:
        raw = read_setting(conn, "bt.min_free_space_gb")
        try:
            min_free_gb = int(raw) if raw is not None else 50
        except (TypeError, ValueError):
            min_free_gb = 50
        return max(0, min_free_gb) * 1024**3

    def _slow_skip_seconds(self, conn: sqlite3.Connection) -> int:
        raw = read_setting(conn, "bt.slow_skip_hours")
        try:
            hours = int(raw) if raw is not None else 6
        except (TypeError, ValueError):
            hours = 6
        return max(0, hours) * 3600

    def _rebalance_downloads(
        self, conn: sqlite3.Connection, *, check_low_space: bool = True
    ) -> dict[str, int]:
        """下载槽位仲裁：优先级（高→低）+ 加入顺序 FIFO；支持低空间暂停与慢元数据降级。

        - 低空间（剩余 < bt.min_free_space_gb）：暂停活跃下载并标记 auto_paused_reason='low_space'，
          空间恢复后自动恢复；
        - 慢元数据（fetching_metadata 超过 bt.slow_skip_hours 且尚未拿到元数据）：暂停并标记
          auto_paused_reason='slow_metadata'，不自动重试，需手工恢复（避免长期占用下载槽位）；
        - 超出 bt.max_active_downloads 的活跃任务回到 queued（auto_paused=False，仅等待槽位）；
        - 空余槽位按 priority DESC, added_at ASC, id ASC 恢复 queued（跳过 auto_paused 的特殊暂停）。
        """
        limit = self._download_limit(conn)
        queued = 0
        resumed = 0
        low_space_paused = 0
        slow_skipped = 0
        now = _now()
        low_space = False
        if check_low_space:
            min_free = self._min_free_bytes(conn)
            if min_free > 0:
                free = shutil.disk_usage(self.settings.data_root).free
                low_space = free < min_free
        if low_space:
            actives = conn.execute(
                "SELECT id, btih FROM tasks WHERE state IN "
                "('fetching_metadata', 'downloading', 'checking') "
                "AND COALESCE(notes, '') NOT LIKE 'import:%' AND COALESCE(notes, '') NOT LIKE 'library:%' "
                "ORDER BY priority DESC, added_at ASC, id ASC"
            ).fetchall()
            for item in actives:
                try:
                    self.engine.pause(str(item["btih"]))
                except Exception:
                    continue
                conn.execute(
                    "UPDATE tasks SET state = 'queued', auto_paused = 1, "
                    "auto_paused_reason = 'low_space', updated_at = ? WHERE id = ?",
                    (now, int(item["id"])),
                )
                queued += 1
                low_space_paused += 1
        slow_sec = self._slow_skip_seconds(conn)
        if slow_sec > 0:
            stale = conn.execute(
                "SELECT id, btih FROM tasks WHERE state = 'fetching_metadata' "
                "AND COALESCE(notes, '') NOT LIKE 'import:%' AND COALESCE(notes, '') NOT LIKE 'library:%' "
                "AND COALESCE(total_size, 0) <= 0 "
                "AND metadata_started_at IS NOT NULL AND metadata_started_at <= ?",
                (now - slow_sec,),
            ).fetchall()
            for item in stale:
                try:
                    self.engine.pause(str(item["btih"]))
                except Exception:
                    continue
                conn.execute(
                    "UPDATE tasks SET state = 'queued', auto_paused = 1, "
                    "auto_paused_reason = 'slow_metadata', metadata_started_at = NULL, "
                    "updated_at = ? WHERE id = ?",
                    (now, int(item["id"])),
                )
                queued += 1
                slow_skipped += 1
        if limit > 0 and not low_space:
            rows = conn.execute(
                "SELECT id, btih FROM tasks WHERE state IN "
                "('fetching_metadata', 'downloading', 'checking') "
                "AND COALESCE(notes, '') NOT LIKE 'import:%' AND COALESCE(notes, '') NOT LIKE 'library:%' "
                "ORDER BY priority DESC, added_at ASC, id ASC"
            ).fetchall()
            for item in rows[limit:]:
                try:
                    self.engine.pause(str(item["btih"]))
                except Exception:
                    continue
                conn.execute(
                    "UPDATE tasks SET state = 'queued', auto_paused = 0, "
                    "auto_paused_reason = NULL, updated_at = ? WHERE id = ?",
                    (now, int(item["id"])),
                )
                queued += 1
        active = self._active_download_count(conn)
        slots = 0 if low_space else (10**9 if limit <= 0 else max(0, limit - active))
        if slots > 0:
            query = (
                "SELECT id, btih FROM tasks WHERE state = 'queued' "
                "AND COALESCE(notes, '') NOT LIKE 'import:%' "
                "AND COALESCE(notes, '') NOT LIKE 'library:%' "
                "AND (auto_paused = 0 OR auto_paused_reason IS NULL "
                "OR auto_paused_reason IN ('download_slot', 'low_space')) "
                "ORDER BY priority DESC, added_at ASC, id ASC"
            )
            params: tuple[Any, ...] = ()
            if limit > 0:
                query += " LIMIT ?"
                params = (slots,)
            for item in conn.execute(query, params).fetchall():
                try:
                    self.engine.resume(str(item["btih"]))
                except Exception:
                    continue
                conn.execute(
                    "UPDATE tasks SET state = 'fetching_metadata', auto_paused = 0, "
                    "auto_paused_reason = NULL, "
                    "metadata_started_at = COALESCE(metadata_started_at, ?), "
                    "started_at = COALESCE(started_at, ?), updated_at = ? WHERE id = ?",
                    (now, now, now, int(item["id"])),
                )
                resumed += 1
        return {
            "queued": queued,
            "resumed": resumed,
            "active_downloads": active + resumed,
            "low_space_paused": low_space_paused,
            "slow_skipped": slow_skipped,
            "low_space": low_space,
        }

    def rebalance_downloads(self) -> dict[str, int]:
        conn = self._connect()
        try:
            self._ensure_settings_seed(conn)
            return self._rebalance_downloads(conn)
        finally:
            conn.close()

    def save_dir(self, row: Any) -> Path:
        try:
            raw = row["save_path"]
        except (KeyError, IndexError):
            raw = None
        relative = str(raw or "").strip() or f"data/{row['btih']}"
        candidate = (self.settings.data_root / relative).resolve()
        root = self.settings.data_root.resolve()
        if root not in candidate.parents and candidate != root:
            raise ApiError(500, "TSB_TASK_PATH_INVALID", "任务保存路径越界")
        return candidate

    def _find(self, conn: sqlite3.Connection, task_id: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise ApiError(404, "TSB_TASK_NOT_FOUND", "任务不存在")
        return row

    def _share_counts(self, conn: sqlite3.Connection, task_id: int) -> tuple[int, int]:
        row = conn.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN enabled = 1 AND (expires_at IS NULL OR expires_at > ?) THEN 1 ELSE 0 END) AS active "
            "FROM share_links WHERE task_id = ?",
            (_now(), task_id),
        ).fetchone()
        return int(row["total"] or 0), int(row["active"] or 0)

    def _view(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row | Mapping[str, Any],
        snapshot: Any | None = None,
        *,
        include_files: bool = False,
    ) -> dict[str, Any]:
        total_shares, active_shares = self._share_counts(conn, int(row["id"]))
        progress = (
            float(snapshot.progress)
            if snapshot is not None
            else (1.0 if row["state"] == "seeding" else 0.0)
        )
        # 下载队列中的任务引擎处于暂停态；对外的状态以 DB 的 queued 为准。
        state = "queued" if row["state"] == "queued" else (
            snapshot.state if snapshot is not None else row["state"]
        )
        queue_position: int | None = None
        priority = int(row["priority"] if "priority" in row.keys() and row["priority"] is not None else 1)
        if row["state"] == "queued":
            # 优先级高的排在前面；同优先级按加入时间与 id FIFO
            qrow = conn.execute(
                "SELECT COUNT(*) AS c FROM tasks WHERE state = 'queued' "
                "AND (COALESCE(priority, 1) > ? OR (COALESCE(priority, 1) = ? AND "
                "(added_at < ? OR (added_at = ? AND id <= ?))))",
                (priority, priority, row["added_at"], row["added_at"], row["id"]),
            ).fetchone()
            queue_position = int(qrow["c"] or 0)
        view: dict[str, Any] = {
            "id": row["id"],
            "btih": row["btih"],
            "topic_id": row["topic_id"],
            "title": row["title"] or row["btih"],
            "magnet": row["magnet"],
            "state": state,
            "progress": progress,
            "total_size": snapshot.total_size if snapshot is not None else int(row["total_size"] or 0),
            "downloaded_bytes": (
                snapshot.downloaded_bytes
                if snapshot is not None
                else int(row["downloaded_bytes"] or 0)
            ),
            "uploaded_bytes": (
                snapshot.uploaded_bytes
                if snapshot is not None
                else int(row["uploaded_bytes"] or 0)
            ),
            "ratio": snapshot.ratio if snapshot is not None else float(row["ratio"] or 0.0),
            "dl_rate": snapshot.dl_rate if snapshot is not None else 0,
            "ul_rate": snapshot.ul_rate if snapshot is not None else 0,
            "num_peers": snapshot.num_peers if snapshot is not None else 0,
            "num_seeds": snapshot.num_seeds if snapshot is not None else 0,
            "save_path": row["save_path"],
            "wanted": bool(row["wanted"]),
            "seeding": bool(row["seeding"]),
            "priority": priority,
            "auto_paused": bool(row["auto_paused"]),
            "auto_paused_reason": row["auto_paused_reason"] if "auto_paused_reason" in row.keys() else None,
            "queue_position": queue_position,
            "selected_file": row["selected_file"] if "selected_file" in row.keys() else None,
            "selection_applied": bool(row["selection_applied"]) if "selection_applied" in row.keys() else False,
            "seeding_since": row["seeding_since"] if "seeding_since" in row.keys() else None,
            "download_limit": int(row["download_limit"] or 0),
            "upload_limit": int(row["upload_limit"] or 0),
            "error": (
                snapshot.error
                if snapshot is not None and snapshot.error
                else row["error"]
            ),
            "added_at": row["added_at"],
            "started_at": row["started_at"],
            "completed_at": row["completed_at"],
            "updated_at": row["updated_at"],
            "share_enabled": active_shares > 0,
            "share_count": total_shares,
            "active_share_count": active_shares,
            "notes": row["notes"],
        }
        if include_files:
            files = self.engine.files(str(row["btih"]))
            view["files"] = [{"path": item.path, "size": item.size} for item in files]
        return view

    def _sync_row(self, conn: sqlite3.Connection, row: sqlite3.Row) -> TorrentSnapshot | None:
        snapshot = self.engine.status(str(row["btih"]))
        if snapshot is None:
            return None
        now = _now()
        updates: dict[str, Any] = {}
        # 下载队列中的任务引擎为暂停态，不被引擎快照覆盖为 paused；
        # 其它恢复/暂停态以引擎为准；错误态保留引擎 errmsg
        if snapshot.state and snapshot.state != row["state"] and not (row["state"] == "queued" and snapshot.state == "paused"):
            updates["state"] = snapshot.state
        title = str(snapshot.name or "").strip()
        if title and (not row["title"] or row["title"] == row["btih"]):
            updates["title"] = title[: _TITLE_MAX]
        for column, value in (
            ("total_size", int(snapshot.total_size)),
            ("downloaded_bytes", int(snapshot.downloaded_bytes)),
            ("uploaded_bytes", int(snapshot.uploaded_bytes)),
        ):
            if int(row[column] or 0) != value:
                updates[column] = value
        ratio = float(snapshot.ratio)
        if abs(float(row["ratio"] or 0.0) - ratio) > 1e-6:
            updates["ratio"] = ratio
        error_value = snapshot.error
        if (row["error"] or None) != (error_value or None):
            updates["error"] = error_value
        if snapshot.state == "seeding" and row["completed_at"] is None:
            updates["completed_at"] = now
        if snapshot.state == "seeding" and ("seeding_since" in row.keys() and row["seeding_since"] is None):
            updates["seeding_since"] = now
        if snapshot.state == "seeding" and row["state"] != "seeding":
            # 首次进入做种（下载完成或重启校验通过）时立即落盘 resume data（含 info 字典）。
            try:
                self.engine.save_fastresume(str(row["btih"]))
            except Exception:
                pass
        if snapshot.state == "seeding" and row["auto_paused"]:
            reason = row["auto_paused_reason"] if "auto_paused_reason" in row.keys() else None
            if reason in (None, "", "seed_slot"):
                updates["auto_paused"] = 0
                updates["auto_paused_reason"] = None
        if (
            row["started_at"] is None
            and row["state"] != "queued"
            and snapshot.state not in ("queued", "paused")
        ):
            updates["started_at"] = now
        if (
            "selected_file" in row.keys()
            and row["selected_file"]
            and not ("selection_applied" in row.keys() and row["selection_applied"])
            and int(snapshot.total_size or 0) > 0
        ):
            selector = getattr(self.engine, "select_files", None)
            if callable(selector):
                try:
                    matched = int(selector(str(row["btih"]), str(row["selected_file"])))
                except Exception:
                    matched = 0
                if matched > 0:
                    updates["selection_applied"] = 1
        if updates:
            updates["updated_at"] = now
            columns = ", ".join(f"{name} = ?" for name in updates)
            conn.execute(f"UPDATE tasks SET {columns} WHERE id = ?", [*updates.values(), row["id"]])
            refreshed = conn.execute("SELECT * FROM tasks WHERE id = ?", (row["id"],)).fetchone()
            if refreshed is not None:
                row = refreshed
        return snapshot

    def _sync_and_rebalance(
        self, conn: sqlite3.Connection, row: sqlite3.Row
    ) -> tuple[sqlite3.Row, TorrentSnapshot | None]:
        self._sync_row(conn, row)
        self._rebalance_downloads(conn)
        self._rebalance_seeds(conn)
        fresh = self._find(conn, int(row["id"]))
        snapshot = self.engine.status(str(fresh["btih"]))
        if (
            snapshot is not None
            and snapshot.state != fresh["state"]
            and snapshot.state in ("seeding", "paused")
            and fresh["state"] in ("seeding", "paused")
        ):
            snapshot.state = str(fresh["state"])
        return fresh, snapshot

    # —— 生命周期 ——

    def _add_to_engine(
        self, row: Mapping[str, Any], *, paused: bool, seed_mode: bool = False
    ) -> None:
        directory = self.save_dir(row)
        directory.mkdir(parents=True, exist_ok=True)
        btih = str(row["btih"])
        torrent_file = self.settings.state_dir / "torrents" / f"{btih}.torrent"
        try:
            self.engine.add(
                btih,
                str(row["magnet"]),
                directory,
                paused=paused,
                download_limit=int(row["download_limit"] or 0),
                upload_limit=int(row["upload_limit"] or 0),
                seed_mode=seed_mode,
                torrent_file=torrent_file if torrent_file.is_file() else None,
            )
        except EngineError as cause:
            raise ApiError(503, "TSB_ENGINE_ERROR", str(cause)) from cause
        except Exception as cause:  # 防御性：libtorrent 绑定异常
            raise ApiError(503, "TSB_ENGINE_ERROR", f"引擎操作失败：{cause}") from cause

    def _check_disk_space(self, conn: sqlite3.Connection, estimated_bytes: int = 0) -> None:
        min_free_gb = read_setting(conn, "bt.min_free_space_gb")
        try:
            min_free_gb = int(min_free_gb) if min_free_gb is not None else 50
        except (TypeError, ValueError):
            min_free_gb = 50
        if min_free_gb > 0:
            usage = shutil.disk_usage(self.settings.data_root)
            threshold = min_free_gb * 1024**3
            estimated = max(0, int(estimated_bytes or 0))
            if usage.free < threshold or (estimated > 0 and usage.free - estimated < threshold):
                need_gb = (threshold + estimated) / 1024**3
                raise ApiError(
                    507,
                    "TSB_LOW_DISK_SPACE",
                    f"数据卷剩余空间不足（需保留 {min_free_gb} GB，任务预计 {estimated / 1024**3:.2f} GB，"
                    f"至少需剩余 {need_gb:.2f} GB），已暂停新任务",
                )

    def _resolve_import_dir(self, raw_path: Any) -> tuple[Path, str]:
        """导入目录解析：须为 data/ 下已存在且含数据文件的目录；返回 (绝对路径, 相对数据根 save_path)。"""
        if not isinstance(raw_path, str) or raw_path.strip() == "":
            raise ApiError(400, "TSB_INVALID_REQUEST", "path 须为非空字符串")
        text = raw_path.strip()
        candidate = Path(text)
        if not candidate.is_absolute():
            candidate = self.settings.data_root / candidate
        resolved = candidate.resolve(strict=False)
        data_dir = self.settings.data_dir.resolve()
        if resolved == data_dir or data_dir not in resolved.parents:
            raise ApiError(
                400,
                "TSB_IMPORT_PATH_INVALID",
                f"导入目录须为数据目录 data/ 下的子目录（path={text}）",
            )
        if not resolved.is_dir():
            raise ApiError(
                400,
                "TSB_IMPORT_PATH_INVALID",
                f"导入目录不存在或不是目录（path={text}）",
            )
        has_data_file = False
        for item in resolved.rglob("*"):
            name = item.name
            if name == ".DS_Store" or name.startswith("._"):
                continue
            if item.is_file() and not item.is_symlink():
                has_data_file = True
                break
        if not has_data_file:
            raise ApiError(
                400,
                "TSB_IMPORT_PATH_INVALID",
                f"导入目录为空（未发现已有数据文件）：{text}",
            )
        relative = resolved.relative_to(self.settings.data_root.resolve()).as_posix()
        return resolved, relative

    def _resolve_parent_dir(self, raw_path: Any) -> tuple[Path, str]:
        """批量导入的父目录解析：须在 data/ 内（可为 data/ 本身）且为已存在目录。"""
        if not isinstance(raw_path, str) or raw_path.strip() == "":
            raise ApiError(400, "TSB_INVALID_REQUEST", "parent_path 须为非空字符串")
        text = raw_path.strip()
        candidate = Path(text)
        if not candidate.is_absolute():
            candidate = self.settings.data_root / candidate
        resolved = candidate.resolve(strict=False)
        data_dir = self.settings.data_dir.resolve()
        if resolved != data_dir and data_dir not in resolved.parents:
            raise ApiError(
                400,
                "TSB_IMPORT_PATH_INVALID",
                f"父目录须为数据目录 data/ 下的子目录（parent_path={text}）",
            )
        if not resolved.is_dir():
            raise ApiError(
                400,
                "TSB_IMPORT_PATH_INVALID",
                f"父目录不存在或不是目录（parent_path={text}）",
            )
        relative = resolved.relative_to(self.settings.data_root.resolve()).as_posix()
        return resolved, relative

    @staticmethod
    def _is_hidden_or_junk(name: str) -> bool:
        return name.startswith(".") or name == ".DS_Store" or name.startswith("._")

    def import_batch(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """批量扫描父目录下的子目录并逐个导入做种。

        输入：`{parent_path, seed_mode?, recursive?}`。
        - 复用既有单任务 `import_task` 路径逐项导入；
        - 无法识别/非法的目录记入 `skipped` 并给原因，不中断整批；
        - 返回汇总计数与逐项结果：`imported / duplicate / skipped / failed`。
        """
        parent_input = payload.get("parent_path")
        seed_mode_input = payload.get("seed_mode", False)
        recursive_input = payload.get("recursive", False)
        if seed_mode_input is not None and not isinstance(seed_mode_input, bool):
            raise ApiError(400, "TSB_INVALID_REQUEST", "seed_mode 须为布尔值")
        if recursive_input is not None and not isinstance(recursive_input, bool):
            raise ApiError(400, "TSB_INVALID_REQUEST", "recursive 须为布尔值")
        seed_mode = bool(seed_mode_input)
        recursive = bool(recursive_input)

        parent_dir, parent_rel = self._resolve_parent_dir(parent_input)

        if recursive:
            candidates = [p for p in parent_dir.rglob("*") if p.is_dir()]
        else:
            candidates = [p for p in parent_dir.iterdir() if p.is_dir()]
        candidates = [p for p in candidates if not self._is_hidden_or_junk(p.name)]
        # 稳定顺序，便于结果复现
        candidates.sort(key=lambda p: p.as_posix())

        items: list[dict[str, Any]] = []
        counts = {"imported": 0, "duplicate": 0, "skipped": 0, "failed": 0}
        data_root = self.settings.data_root.resolve()

        for directory in candidates:
            relative = directory.resolve().relative_to(data_root).as_posix()
            entry: dict[str, Any] = {"path": relative, "status": ""}
            try:
                view, duplicate = self.import_task(
                    {"path": relative, "seed_mode": seed_mode}
                )
                entry["btih"] = view.get("btih")
                entry["title"] = view.get("title")
                if duplicate:
                    entry["status"] = "duplicate"
                    counts["duplicate"] += 1
                else:
                    entry["status"] = "imported"
                    counts["imported"] += 1
            except ApiError as exc:
                entry["reason"] = exc.message
                # 400/404 属目录本身不可导入（空/越界/非法名），记 skipped；其余记 failed
                if exc.status in (400, 404):
                    entry["status"] = "skipped"
                    counts["skipped"] += 1
                else:
                    entry["status"] = "failed"
                    counts["failed"] += 1
            items.append(entry)

        return {
            "parent_path": parent_rel,
            "total": len(items),
            **counts,
            "items": items,
        }

    def create_task(self, payload: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
        game_id = payload.get("game_id")
        magnet_input = payload.get("magnet")
        title_input = payload.get("title")
        variant_input = payload.get("variant_id")
        priority = parse_priority(payload.get("priority", 1)) if payload.get("priority") is not None else 1
        selected_file = _validate_selected_file(payload.get("selected_file"))
        if game_id is not None and magnet_input not in (None, ""):
            raise ApiError(400, "TSB_INVALID_REQUEST", "game_id 与 magnet 只能提供一个")
        if variant_input is not None and game_id is None:
            raise ApiError(400, "TSB_INVALID_REQUEST", "variant_id 须与 game_id 一起使用")
        if game_id is None and not magnet_input:
            raise ApiError(400, "TSB_INVALID_REQUEST", "需要提供 game_id 或 magnet")
        if title_input is not None and not isinstance(title_input, str):
            raise ApiError(400, "TSB_INVALID_REQUEST", "title 须为字符串")

        conn = self._connect()
        try:
            self._ensure_settings_seed(conn)
            topic_id: str | None = None
            title = (title_input or "").strip()[:_TITLE_MAX]
            magnet_raw = ""
            estimated_bytes = 0
            if game_id is not None:
                if not isinstance(game_id, int) or isinstance(game_id, bool):
                    raise ApiError(400, "TSB_INVALID_REQUEST", "game_id 须为整数")
                game = conn.execute(
                    "SELECT id, topic_id, title, magnet, size_bytes, raw_json FROM games WHERE id = ?",
                    (game_id,),
                ).fetchone()
                if game is None:
                    raise ApiError(404, "TSB_GAME_NOT_FOUND", "游戏不存在")
                magnet_raw = str(game["magnet"] or "").strip()
                topic_id = str(game["topic_id"]) if game["topic_id"] is not None else None
                title = title or str(game["title"] or "").strip()[:_TITLE_MAX]
                estimated_bytes = int(game["size_bytes"] or 0)
                raw: dict[str, Any] = {}
                try:
                    parsed_raw = json.loads(game["raw_json"] or "{}")
                    if isinstance(parsed_raw, dict):
                        raw = parsed_raw
                except (TypeError, json.JSONDecodeError):
                    raw = {}
                if selected_file is None:
                    default_file = raw.get("selected_file_path") or raw.get("file_path")
                    selected_file = _validate_selected_file(default_file)
                if variant_input is not None:
                    raw_variants = raw.get("variants")
                    variants: list[Any] = raw_variants if isinstance(raw_variants, list) else []
                    chosen = None
                    if isinstance(variant_input, int) and not isinstance(variant_input, bool):
                        if 0 <= variant_input < len(variants):
                            chosen = variants[variant_input]
                    else:
                        for candidate in variants:
                            if isinstance(candidate, dict) and str(candidate.get("id") or "") == str(variant_input):
                                chosen = candidate
                                break
                    if not isinstance(chosen, dict):
                        raise ApiError(404, "TSB_VARIANT_NOT_FOUND", "游戏版本/ROM 变体不存在")
                    variant_magnet = str(chosen.get("magnet") or "").strip()
                    if variant_magnet:
                        magnet_raw = variant_magnet
                    if chosen.get("topic_id") not in (None, ""):
                        topic_id = str(chosen["topic_id"])
                    variant_file = _validate_selected_file(chosen.get("file_path"))
                    if variant_file is not None:
                        selected_file = variant_file
                    variant_size = _parse_size_text(str(chosen.get("size") or ""))
                    if variant_size:
                        estimated_bytes = variant_size
            else:
                magnet_raw = str(magnet_input or "").strip()
            btih = parse_btih(magnet_raw)
            if btih is None:
                raise ApiError(400, "TSB_INVALID_MAGNET", "磁力链接非法或缺少 btih")

            existing = conn.execute("SELECT * FROM tasks WHERE btih = ?", (btih,)).fetchone()
            if existing is not None:
                fresh, snapshot = self._sync_and_rebalance(conn, existing)
                return self._view(conn, fresh, snapshot), True

            self._check_disk_space(conn, estimated_bytes)
            # 活跃下载槽位已满时不再拒绝，而是入队等待（引擎暂停，Db 状态 queued），
            # 槽位释放（暂停/删除/下载完成/调高上限）后按优先级+FIFO 自动恢复。
            queued = not self._has_download_slot(conn)

            now = _now()
            seeding = 1 if read_setting(conn, "bt.seed_after_download") else 0
            conn.execute(
                "INSERT INTO tasks (btih, topic_id, title, magnet, save_path, state, wanted, seeding, "
                "added_at, updated_at, share_enabled, priority, selected_file, selection_applied, "
                "metadata_started_at) VALUES (?, ?, ?, ?, ?, 'queued', 1, ?, ?, ?, 0, ?, ?, 0, ?)",
                (
                    btih, topic_id, title or btih, magnet_raw, f"data/{btih}", seeding, now, now,
                    priority, selected_file, None if queued else now,
                ),
            )
            row = conn.execute("SELECT * FROM tasks WHERE btih = ?", (btih,)).fetchone()
            try:
                self._add_to_engine(row, paused=queued)
            except ApiError as exc:
                conn.execute(
                    "UPDATE tasks SET state = 'error', error = ?, updated_at = ? WHERE id = ?",
                    (exc.message, _now(), row["id"]),
                )
                raise
            if not queued:
                conn.execute(
                    "UPDATE tasks SET state = 'fetching_metadata', started_at = ?, updated_at = ? WHERE id = ?",
                    (now, now, row["id"]),
                )
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (row["id"],)).fetchone()
            snapshot = self._sync_row(conn, row)
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (row["id"],)).fetchone()
            return self._view(conn, row, snapshot), False
        finally:
            conn.close()

    def import_task(self, payload: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
        """导入 data/ 下已有数据做种：`{path, magnet? | game_id?, title?, seed_mode?}`。

        - `path` 为数据根相对路径（须位于 `data/` 下，非空目录）；
        - 未给 `magnet`/`game_id` 时，按目录名（40 位 hex / 32 位 base32 infohash）推断 btih，
          并尝试匹配目录库 `games` 取 magnet/标题/topic；
        - 默认先做全量哈希校验（libtorrent 校验本地数据后进入 seeding）；
          `seed_mode=true` 跳过校验直接做种；
        - 重复 btih 按既有任务返回 `duplicate: true`；导入记录 `notes=import:<path>`。
        """
        game_id = payload.get("game_id")
        magnet_input = payload.get("magnet")
        title_input = payload.get("title")
        seed_mode_input = payload.get("seed_mode", False)
        if game_id is not None and magnet_input not in (None, ""):
            raise ApiError(400, "TSB_INVALID_REQUEST", "game_id 与 magnet 只能提供一个")
        if title_input is not None and not isinstance(title_input, str):
            raise ApiError(400, "TSB_INVALID_REQUEST", "title 须为字符串")
        if seed_mode_input is not None and not isinstance(seed_mode_input, bool):
            raise ApiError(400, "TSB_INVALID_REQUEST", "seed_mode 须为布尔值")
        seed_mode = bool(seed_mode_input)
        directory, relative = self._resolve_import_dir(payload.get("path"))

        conn = self._connect()
        try:
            self._ensure_settings_seed(conn)
            topic_id: str | None = None
            title = (title_input or "").strip()[:_TITLE_MAX]
            magnet_raw = ""
            if game_id is not None:
                if not isinstance(game_id, int) or isinstance(game_id, bool):
                    raise ApiError(400, "TSB_INVALID_REQUEST", "game_id 须为整数")
                game = conn.execute(
                    "SELECT id, topic_id, title, magnet FROM games WHERE id = ?", (game_id,)
                ).fetchone()
                if game is None:
                    raise ApiError(404, "TSB_GAME_NOT_FOUND", "游戏不存在")
                magnet_raw = str(game["magnet"] or "").strip()
                topic_id = str(game["topic_id"]) if game["topic_id"] is not None else None
                title = title or str(game["title"] or "").strip()[:_TITLE_MAX]
            elif magnet_input:
                magnet_raw = str(magnet_input).strip()
            else:
                inferred = parse_btih_token(directory.name)
                if inferred is None:
                    raise ApiError(
                        400,
                        "TSB_INVALID_REQUEST",
                        "未提供 magnet/game_id，且导入目录名不是 infohash（40 位 hex 或 32 位 base32）",
                    )
                game = conn.execute(
                    "SELECT id, topic_id, title, magnet FROM games "
                    "WHERE btih = ? AND magnet IS NOT NULL AND magnet != '' LIMIT 1",
                    (inferred,),
                ).fetchone()
                if game is not None:
                    magnet_raw = str(game["magnet"] or "").strip()
                    topic_id = str(game["topic_id"]) if game["topic_id"] is not None else None
                    title = title or str(game["title"] or "").strip()[:_TITLE_MAX]
                    if not magnet_raw:
                        magnet_raw = f"magnet:?xt=urn:btih:{inferred}"
                else:
                    magnet_raw = f"magnet:?xt=urn:btih:{inferred}"
            btih = parse_btih(magnet_raw)
            if btih is None:
                raise ApiError(400, "TSB_INVALID_MAGNET", "磁力链接非法或缺少 btih")

            existing = conn.execute("SELECT * FROM tasks WHERE btih = ?", (btih,)).fetchone()
            if existing is not None:
                fresh, snapshot = self._sync_and_rebalance(conn, existing)
                return self._view(conn, fresh, snapshot), True

            self._check_disk_space(conn)

            now = _now()
            seeding = 1 if read_setting(conn, "bt.seed_after_download") else 0
            notes = f"import:{relative}" + (" (seed_mode)" if seed_mode else "")
            conn.execute(
                "INSERT INTO tasks (btih, topic_id, title, magnet, save_path, state, wanted, seeding, "
                "added_at, updated_at, share_enabled, notes) "
                "VALUES (?, ?, ?, ?, ?, 'queued', 1, ?, ?, ?, 0, ?)",
                (btih, topic_id, title or btih, magnet_raw, relative, seeding, now, now, notes),
            )
            row = conn.execute("SELECT * FROM tasks WHERE btih = ?", (btih,)).fetchone()
            try:
                self._add_to_engine(row, paused=False, seed_mode=seed_mode)
            except ApiError as exc:
                conn.execute(
                    "UPDATE tasks SET state = 'error', error = ?, updated_at = ? WHERE id = ?",
                    (exc.message, _now(), row["id"]),
                )
                raise
            conn.execute(
                "UPDATE tasks SET started_at = ?, metadata_started_at = ?, updated_at = ? WHERE id = ?",
                (now, now, now, row["id"]),
            )
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (row["id"],)).fetchone()
            fresh, snapshot = self._sync_and_rebalance(conn, row)
            return self._view(conn, fresh, snapshot), False
        finally:
            conn.close()

    def create_library_seed_task(
        self,
        *,
        btih: str,
        magnet: str,
        title: str,
        save_path: str,
        root_name: str,
        topic_id: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """自建游戏制种后的做种任务：直接 seed_mode 做种（对应 `state/torrents/<btih>.torrent`）。

        `save_path` 为数据根相对父目录（如 `data/library`），`root_name` 为种子根名称（目录/文件名），
        `notes=library:<root_name>` 用于重启恢复 seed_mode 与删除数据时只清理本游戏目录。
        """
        conn = self._connect()
        try:
            self._ensure_settings_seed(conn)
            existing = conn.execute("SELECT * FROM tasks WHERE btih = ?", (btih,)).fetchone()
            if existing is not None:
                fresh, snapshot = self._sync_and_rebalance(conn, existing)
                return self._view(conn, fresh, snapshot), True
            now = _now()
            notes = f"library:{root_name}"
            conn.execute(
                "INSERT INTO tasks (btih, topic_id, title, magnet, save_path, state, wanted, seeding, "
                "added_at, updated_at, share_enabled, notes, started_at, metadata_started_at, completed_at, "
                "seeding_since) VALUES (?, ?, ?, ?, ?, 'queued', 1, 1, ?, ?, 0, ?, ?, ?, ?, ?)",
                (
                    btih, topic_id, (title or root_name)[:_TITLE_MAX], magnet, save_path,
                    now, now, notes, now, now, now, now,
                ),
            )
            row = conn.execute("SELECT * FROM tasks WHERE btih = ?", (btih,)).fetchone()
            try:
                self._add_to_engine(row, paused=False, seed_mode=True)
            except ApiError as exc:
                conn.execute(
                    "UPDATE tasks SET state = 'error', error = ?, updated_at = ? WHERE id = ?",
                    (exc.message, _now(), row["id"]),
                )
                raise
            fresh, snapshot = self._sync_and_rebalance(conn, row)
            return self._view(conn, fresh, snapshot), False
        finally:
            conn.close()

    def list_tasks(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM tasks ORDER BY id DESC").fetchall()
            for row in rows:
                self._sync_row(conn, row)
            self._rebalance_downloads(conn)
            self._rebalance_seeds(conn)
            views: list[dict[str, Any]] = []
            for old_row in rows:
                fresh = self._find(conn, int(old_row["id"]))
                snapshot = self.engine.status(str(fresh["btih"]))
                if (
                    snapshot is not None
                    and snapshot.state != fresh["state"]
                    and snapshot.state in ("seeding", "paused")
                    and fresh["state"] in ("seeding", "paused")
                ):
                    snapshot.state = str(fresh["state"])
                views.append(self._view(conn, fresh, snapshot))
            return views
        finally:
            conn.close()

    def get_task(self, task_id: int) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = self._find(conn, task_id)
            fresh, snapshot = self._sync_and_rebalance(conn, row)
            return self._view(conn, fresh, snapshot, include_files=True)
        finally:
            conn.close()

    def pause_task(self, task_id: int) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = self._find(conn, task_id)
            try:
                self.engine.pause(str(row["btih"]))
            except EngineError as cause:
                raise ApiError(503, "TSB_ENGINE_ERROR", str(cause)) from cause
            now = _now()
            conn.execute(
                "UPDATE tasks SET state = 'paused', auto_paused = 0, auto_paused_reason = NULL, "
                "updated_at = ? WHERE id = ?",
                (now, task_id),
            )
            row = self._find(conn, task_id)
            fresh, snapshot = self._sync_and_rebalance(conn, row)
            return self._view(conn, fresh, snapshot)
        finally:
            conn.close()

    def resume_task(self, task_id: int) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = self._find(conn, task_id)
            snapshot = self.engine.status(str(row["btih"]))
            will_seed = (
                (snapshot is not None and float(snapshot.progress) >= 1.0)
                or row["completed_at"] is not None
            )
            if will_seed:
                limit = self._seed_limit(conn)
                if limit > 0:
                    active_row = conn.execute(
                        "SELECT COUNT(*) AS c FROM tasks WHERE id != ? AND state = 'seeding'",
                        (task_id,),
                    ).fetchone()
                    if int(active_row["c"] or 0) >= limit:
                        raise ApiError(
                            409,
                            "TSB_MAX_ACTIVE_SEEDS",
                            f"活跃做种任务已达上限（{limit}），请先暂停其它做种任务或调高 bt.max_active_seeds",
                        )
            elif (
                row["state"] not in _ACTIVE_DOWNLOAD_STATES
                and not self._has_download_slot(conn)
            ):
                # 下载并发已满：不报错，进入下载队列等待槽位（与新建任务入队同一队列）。
                conn.execute(
                    "UPDATE tasks SET state = 'queued', auto_paused = 0, auto_paused_reason = NULL, "
                    "metadata_started_at = NULL, updated_at = ? WHERE id = ?",
                    (_now(), task_id),
                )
                row = self._find(conn, task_id)
                fresh, snapshot = self._sync_and_rebalance(conn, row)
                return self._view(conn, fresh, snapshot)
            try:
                self.engine.resume(str(row["btih"]))
            except EngineError as cause:
                raise ApiError(503, "TSB_ENGINE_ERROR", str(cause)) from cause
            conn.execute(
                "UPDATE tasks SET state = 'downloading', auto_paused = 0, auto_paused_reason = NULL, "
                "metadata_started_at = COALESCE(metadata_started_at, ?), updated_at = ? "
                "WHERE id = ?",
                (_now(), _now(), task_id),
            )
            row = self._find(conn, task_id)
            fresh, snapshot = self._sync_and_rebalance(conn, row)
            return self._view(conn, fresh, snapshot)
        finally:
            conn.close()

    def recheck_task(self, task_id: int) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = self._find(conn, task_id)
            try:
                self.engine.recheck(str(row["btih"]))
            except EngineError as cause:
                raise ApiError(503, "TSB_ENGINE_ERROR", str(cause)) from cause
            conn.execute(
                "UPDATE tasks SET state = 'checking', updated_at = ? WHERE id = ?",
                (_now(), task_id),
            )
            row = self._find(conn, task_id)
            fresh, snapshot = self._sync_and_rebalance(conn, row)
            return self._view(conn, fresh, snapshot)
        finally:
            conn.close()

    def update_task(self, task_id: int, payload: Mapping[str, Any]) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        for key in ("download_limit", "upload_limit"):
            if key in payload and payload[key] is not None:
                value = payload[key]
                if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > _LIMIT_MAX:
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 须为 0~{_LIMIT_MAX} 的整数")
                updates[key] = value
        if "seeding" in payload and payload["seeding"] is not None:
            if not isinstance(payload["seeding"], bool):
                raise ApiError(400, "TSB_INVALID_REQUEST", "seeding 须为布尔值")
            updates["seeding"] = 1 if payload["seeding"] else 0
        if "title" in payload and payload["title"] is not None:
            if not isinstance(payload["title"], str) or payload["title"].strip() == "":
                raise ApiError(400, "TSB_INVALID_REQUEST", "title 须为非空字符串")
            updates["title"] = payload["title"].strip()[:_TITLE_MAX]
        if "priority" in payload and payload["priority"] is not None:
            updates["priority"] = parse_priority(payload["priority"])
        if "selected_file" in payload:
            updates["selected_file"] = _validate_selected_file(payload["selected_file"])
        if not updates:
            raise ApiError(400, "TSB_INVALID_REQUEST", "没有可更新的字段")
        conn = self._connect()
        try:
            self._find(conn, task_id)
            updates["updated_at"] = _now()
            if "selected_file" in updates:
                # 重选文件后让巡检重新把文件优先级应用到引擎。
                updates["selection_applied"] = 0
            columns = ", ".join(f"{name} = ?" for name in updates)
            conn.execute(f"UPDATE tasks SET {columns} WHERE id = ?", [*updates.values(), task_id])
            fresh = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if "download_limit" in updates or "upload_limit" in updates:
                try:
                    self.engine.set_limits(
                        str(fresh["btih"]),
                        int(fresh["download_limit"] or 0),
                        int(fresh["upload_limit"] or 0),
                    )
                except EngineError:
                    pass
            fresh, snapshot = self._sync_and_rebalance(conn, fresh)
            return self._view(conn, fresh, snapshot)
        finally:
            conn.close()

    def delete_task(self, task_id: int, *, delete_data: bool = False) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = self._find(conn, task_id)
            btih = str(row["btih"])
            directory = self.save_dir(row)
            try:
                self.engine.remove(btih)
            except Exception:
                pass
            conn.execute("DELETE FROM share_links WHERE task_id = ?", (task_id,))
            conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            if delete_data and directory.is_dir():
                data_root = self.settings.data_dir.resolve()
                if data_root in directory.parents or directory == data_root:
                    notes = str(row["notes"] or "")
                    if notes.startswith("library:"):
                        # 自建游戏任务的 save_path 是游戏目录的父目录：只删除本游戏根，避免误删同目录其他游戏。
                        root_name = notes[len("library:") :].strip().strip("/")
                        target = (directory / root_name).resolve() if root_name else None
                        if target is not None and directory.resolve() in target.parents:
                            if target.is_dir():
                                shutil.rmtree(target, ignore_errors=True)
                            elif target.is_file():
                                target.unlink(missing_ok=True)
                    else:
                        shutil.rmtree(directory, ignore_errors=True)
            try:
                (self.settings.state_dir / f"{btih}.fastresume").unlink(missing_ok=True)
            except OSError:
                pass
            self._rebalance_downloads(conn)
            self._rebalance_seeds(conn)
            return {"deleted": True, "id": task_id, "data_deleted": bool(delete_data)}
        finally:
            conn.close()

    # —— 启动恢复 / 统计 ——

    def restore_on_startup(self) -> None:
        """重启后按 DB 恢复任务：优先 fastresume（引擎内部处理），保留暂停状态。"""
        conn = self._connect()
        try:
            self._ensure_settings_seed(conn)
            rows = conn.execute("SELECT * FROM tasks ORDER BY id ASC").fetchall()
            now_reset = _now()
            for row in rows:
                if row["state"] == "error":
                    continue
                if row["state"] == "queued":
                    conn.execute(
                        "UPDATE tasks SET metadata_started_at = NULL WHERE id = ?", (row["id"],)
                    )
                elif row["state"] == "fetching_metadata":
                    conn.execute(
                        "UPDATE tasks SET metadata_started_at = COALESCE(metadata_started_at, ?) WHERE id = ?",
                        (now_reset, row["id"]),
                    )
                if row["selected_file"]:
                    conn.execute("UPDATE tasks SET selection_applied = 0 WHERE id = ?", (row["id"],))
                try:
                    self._add_to_engine(
                        row,
                        paused=row["state"] in ("paused", "queued"),
                        seed_mode=str(row["notes"] or "").startswith("library:"),
                    )
                except ApiError:
                    now = _now()
                    conn.execute(
                        "UPDATE tasks SET state = 'error', error = ?, updated_at = ? WHERE id = ?",
                        ("启动恢复失败（引擎不可用）", now, row["id"]),
                    )
                    continue
                self._sync_row(conn, row)
            self._rebalance_downloads(conn)
            self._rebalance_seeds(conn)
        finally:
            conn.close()

    def maintenance(self) -> dict[str, Any]:
        """后台维护：队列/做种仲裁、断点续传自愈、单文件选择补应用与低空间保护。"""
        conn = self._connect()
        try:
            self._ensure_settings_seed(conn)
            now = _now()
            healed_resume = 0
            reattached = 0
            selections = 0
            rows = conn.execute("SELECT * FROM tasks ORDER BY id ASC").fetchall()
            for row in rows:
                if row["state"] == "error":
                    continue
                btih = str(row["btih"])
                snapshot = self.engine.status(btih)
                if snapshot is None:
                    # DB 有任务但引擎丢失（非暂停/排队态）：按原状态重新挂载
                    try:
                        self._add_to_engine(
                            row,
                            paused=row["state"] in ("paused", "queued"),
                            seed_mode=str(row["notes"] or "").startswith("library:"),
                        )
                        reattached += 1
                    except ApiError:
                        continue
                    snapshot = self.engine.status(btih)
                elif row["state"] in ("seeding", "downloading"):
                    resume_path = self.settings.state_dir / f"{btih}.fastresume"
                    if not resume_path.is_file():
                        try:
                            if self.engine.save_fastresume(btih):
                                healed_resume += 1
                        except Exception:
                            pass
                if snapshot is not None and row["selected_file"] and not row["selection_applied"] and int(snapshot.total_size or 0) > 0:
                    selector = getattr(self.engine, "select_files", None)
                    if callable(selector):
                        try:
                            if int(selector(btih, str(row["selected_file"]))) > 0:
                                conn.execute(
                                    "UPDATE tasks SET selection_applied = 1, updated_at = ? WHERE id = ?",
                                    (now, int(row["id"])),
                                )
                                selections += 1
                        except Exception:
                            pass
                if snapshot is not None and snapshot.state == "seeding" and row["seeding_since"] is None:
                    conn.execute(
                        "UPDATE tasks SET seeding_since = COALESCE(completed_at, ?) WHERE id = ?",
                        (now, int(row["id"])),
                    )
            dl = self._rebalance_downloads(conn)
            seeds = self._rebalance_seeds(conn)
            return {
                "reattached": reattached,
                "healed_resume": healed_resume,
                "selections": selections,
                "downloads": dl,
                "seeds": seeds,
            }
        finally:
            conn.close()

    def system_stats(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT btih, state FROM tasks").fetchall()
            counts: dict[str, int] = {}
            btihs: list[str] = []
            for row in rows:
                counts[str(row["state"])] = counts.get(str(row["state"]), 0) + 1
                btihs.append(str(row["btih"]))
            port = read_setting(conn, "bt.listen_port") or 6881
            global_dl = read_setting(conn, "bt.global_download_limit") or 0
            global_ul = read_setting(conn, "bt.global_upload_limit") or 0
            min_free_gb = read_setting(conn, "bt.min_free_space_gb")
            try:
                min_free_gb = int(min_free_gb) if min_free_gb is not None else 50
            except (TypeError, ValueError):
                min_free_gb = 50
        finally:
            conn.close()
        usage = shutil.disk_usage(self.settings.data_root)
        total_dl = 0
        total_ul = 0
        for btih in btihs:
            snapshot = self.engine.status(btih)
            if snapshot is not None:
                total_dl += snapshot.dl_rate
                total_ul += snapshot.ul_rate
        return {
            "engine_ready": bool(getattr(self.engine, "ready", False)),
            "listen_port": int(port),
            "global_download_limit": int(global_dl),
            "global_upload_limit": int(global_ul),
            "dl_rate": total_dl,
            "ul_rate": total_ul,
            "task_counts": counts,
            "free_space": usage.free,
            "total_space": usage.total,
            "min_free_space_gb": min_free_gb,
            "low_space": bool(min_free_gb > 0 and usage.free < min_free_gb * 1024**3),
            "data_root": str(self.settings.data_root),
        }
