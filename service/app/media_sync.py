"""G3：设备媒体素材增量同步（平台侧最小闭环；docs/17 §G G3）。

职责边界（硬约束）：
- **设备端严格只读/下载**：复用既有 v47 `LS`（`fs_list` 内部任务）枚举相册目录，复用既有
  设备→平台 `upload` 传输通道拉取文件；不新增 sysmodule 命令、不写/删设备文件、不重启设备。
- **平台归档**：受控目录 ``data_dir/media-sync/<device_id>/``；清单与游标持久化在 SQLite，
  重启后恢复，不重复拉取；同设备同来源路径唯一，按大小判重，成功完成后才推进游标。
- **清理仅限平台归档副本**：须 ``confirmed=true`` 门禁并写审计；绝不删除设备原文件。
- **保守限流**：单文件大小、单同步文件数、总字节、枚举超时都有上限常量；同步运行中拒绝重复触发。

状态机（``device_media_sync.state``）：``idle → running → done / failed``；清理后为 ``cleared``。
后台 tick 由 ``_device_jobs_loop`` 驱动（``advance_all``），HTTP 接口不阻塞在设备等待上。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .config import Settings
from .db import connect
from .errors import ApiError

_logger = logging.getLogger("tsb.media_sync")

# —— 枚举与拉取上限（保守；常量口径，避免拖垮主循环/接口）——
_ALBUM_ROOTS = (
    "/emuMMC/SD00/Nintendo/Album",
    "/Nintendo/Album",
)
_MAX_ENUM_DIRS = 20  # 相册根下最多逐层列举的子目录数
_MAX_FILES_PER_SYNC = 50
_MAX_FILE_BYTES = 64 * 1024 * 1024  # 单文件 64 MiB
_MAX_TOTAL_BYTES = 512 * 1024 * 1024  # 单同步总字节 512 MiB
_ENUM_TIMEOUT_SEC = 12.0
_ENUM_POLL_SEC = 0.5

_ITEM_STATES = ("pending", "synced", "skipped", "failed")

_NAME_RE = re.compile(r"^[^/\\\x00-\x1f]+$")
# LS 回包条目：`D <name>` 目录 / `F <name> <size>` 文件；END 收尾（与前端 parseListing 同口径）。
_ENTRY_RE = re.compile(r"^([DF])\s+(.*?)(?:\s+(-?\d+))?$")


def _now() -> int:
    return int(time.time())


def parse_listing(msg: str) -> list[dict[str, Any]]:
    """解析 `LS` 回包为条目列表；不依赖设备侧 mtime（协议无该字段）。"""
    items: list[dict[str, Any]] = []
    for raw_line in str(msg or "").splitlines():
        line = raw_line.strip()
        if line in ("END", "OK") or line.startswith("ERR") or not line:
            continue
        match = _ENTRY_RE.match(line)
        if not match:
            continue
        kind, name, size = match.group(1), match.group(2).strip(), match.group(3)
        items.append(
            {
                "kind": "dir" if kind == "D" else "file",
                "name": name,
                "size": max(0, int(size)) if size is not None else 0,
            }
        )
    return items


def _safe_rel_path(source_path: str, root: str) -> str | None:
    """把设备绝对路径折算为归档相对路径；越界/非法条目返回 None（平台侧再校验，不信任设备回包）。"""
    if not source_path.startswith(root.rstrip("/") + "/"):
        return None
    rel = source_path[len(root.rstrip("/")):].strip("/")
    if not rel or ".." in rel.split("/"):
        return None
    for seg in rel.split("/"):
        if not seg or seg in (".", "..") or not _NAME_RE.fullmatch(seg):
            return None
    return rel


class MediaSyncService:
    """设备媒体素材增量同步：枚举 → 去重规划 → 复用传输通道拉取 → 归档落清单。"""

    def __init__(self, settings: Settings, devices: Any, notifier: Any | None = None) -> None:
        self.settings = settings
        self.devices = devices
        self.notifier = notifier
        self._lock = threading.RLock()

    # —— 基础工具 ——

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    def _archive_root(self, device_id: str) -> Path:
        return self.settings.data_dir / "media-sync" / device_id

    def _row(self, conn: sqlite3.Connection, device_id: str) -> Any:
        return conn.execute(
            "SELECT * FROM device_media_sync WHERE device_id = ?", (device_id,)
        ).fetchone()

    # —— HTTP 接口：状态查询 ——

    def get_status(self, device_id: str) -> dict[str, Any]:
        self.devices.get_device(device_id)  # 不存在/不可见 → 404（与其他设备只读接口一致）
        conn = self._connect()
        try:
            row = self._row(conn, device_id)
            items = conn.execute(
                "SELECT * FROM device_media_items WHERE device_id = ? ORDER BY id DESC",
                (device_id,),
            ).fetchall()
            return self._status_view(row, items)
        finally:
            conn.close()

    def _status_view(self, row: Any, items: list[Any]) -> dict[str, Any]:
        view_items = [self._item_view(i) for i in items]
        counts = {state: 0 for state in _ITEM_STATES}
        total_bytes = 0
        for item in view_items:
            counts[item["state"]] += 1
            if item["state"] == "synced":
                total_bytes += item["size"]
        summary: dict[str, Any] = {}
        if row is not None:
            try:
                summary = dict(json.loads(str(row["last_summary"] or "{}")))
            except ValueError:
                summary = {}
        return {
            "device_id": "" if row is None else row["device_id"],
            "state": "idle" if row is None else row["state"],
            "last_cursor": 0 if row is None else int(row["last_cursor"] or 0),
            "last_sync_at": 0 if row is None else int(row["last_sync_at"] or 0),
            "pending_count": 0 if row is None else int(row["pending_count"] or 0),
            "error": "" if row is None else str(row["error"] or ""),
            "summary": summary,
            "total_bytes": total_bytes,
            "items": view_items,
        }

    @staticmethod
    def _item_view(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "source_path": str(row["source_path"] or ""),
            "rel_path": str(row["rel_path"] or ""),
            "file_name": str(row["file_name"] or ""),
            "ext": str(row["ext"] or ""),
            "size": int(row["size"] or 0),
            "sha256": str(row["sha256"] or ""),
            "state": str(row["state"] or "pending"),
            "error": str(row["error"] or ""),
            "sync_at": int(row["sync_at"] or 0),
            "last_seen_at": int(row["last_seen_at"] or 0),
            "transfer_id": int(row["transfer_id"] or 0),
        }

    # —— HTTP 接口：触发同步（写权限） ——

    def start_sync(self, device_id: str, actor: str = "") -> dict[str, Any]:
        with self._lock:
            try:
                dev_row = self.devices.get_device(device_id)
            except ApiError:
                raise
            if self.devices._is_offline(dev_row, _now()):
                raise ApiError(409, "TSB_DEVICE_OFFLINE", "设备离线（心跳超时），无法发起媒体同步")
            conn = self._connect()
            try:
                row = self._row(conn, device_id)
                if row is not None and row["state"] == "running":
                    raise ApiError(409, "TSB_SYNC_ALREADY_RUNNING", "已有媒体素材同步在进行中")
                now = _now()
                # 新一轮：清掉上一轮遗留的 pending/failed 标记（已 synced 的清单保留，供增量判重）。
                conn.execute(
                    "UPDATE device_media_items SET state = CASE WHEN state = 'synced' THEN state ELSE 'pending' END,"
                    " error = '', transfer_id = 0 WHERE device_id = ? AND state != 'synced'",
                    (device_id,),
                )
                conn.execute(
                    "INSERT INTO device_media_sync (device_id, state, last_cursor, last_sync_at, last_summary,"
                    " pending_count, error, updated_at) VALUES (?, 'running', ?, ?, '{}', 0, '', ?)"
                    " ON CONFLICT(device_id) DO UPDATE SET state = 'running', error = '',"
                    " last_summary = '{}', pending_count = 0, updated_at = ?",
                    (device_id, now, now, now, now),
                )
                conn.commit()
            finally:
                conn.close()
        _logger.info("媒体同步已触发：device=%s actor=%s", device_id, actor)
        return self.get_status(device_id)

    # —— 后台 tick：推进一轮同步 ——

    def advance_all(self) -> None:
        """后台循环调用：对所有 running 状态的设备各推进一轮（幂等、可中断恢复）。"""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT device_id FROM device_media_sync WHERE state = 'running'"
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            try:
                self.advance_device(row["device_id"])
            except Exception:  # noqa: BLE001 —— 单轮异常不拖垮后台循环
                _logger.exception("媒体同步推进失败：device=%s", row["device_id"])

    def advance_device(self, device_id: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                row = self._row(conn, device_id)
                if row is None or row["state"] != "running":
                    return
                # 阶段 A：枚举（尚未在本轮列出过）。
                listing, reason = self._enumerate(conn, device_id)
                if reason is not None:
                    self._fail(conn, device_id, reason)
                    return
                # 阶段 B：增量规划（去重 / 超限跳过）。
                plan = self._plan(conn, device_id, listing)
                # 阶段 C：为待拉取项创建上传传输（受上限保护）。
                self._dispatch_pending(conn, device_id)
                # 阶段 D：在途传输终态归档 / 失败收口。
                settled = self._settle(conn, device_id)
                pending = self._count_pending(conn, device_id)
                conn.execute(
                    "UPDATE device_media_sync SET pending_count = ? WHERE device_id = ?",
                    (pending, device_id),
                )
                conn.commit()
                # 还有在途传输或待拉取项时保持 running；全部收口后完成并推进游标。
                if pending == 0 and settled["active"] == 0:
                    self._complete(conn, device_id, plan, settled)
            finally:
                conn.close()

    # —— 阶段 A：枚举（只读 LS，内部任务） ——

    def _enumerate(self, conn: sqlite3.Connection, device_id: str) -> tuple[list[dict[str, Any]], str | None]:
        # 已在本轮持久化过清单（重启恢复后不重复枚举）——由 summary 中 enumerated 标记判定。
        row = self._row(conn, device_id)
        if row is not None and bool(json.loads(str(row["last_summary"] or "{}")).get("enumerated")):
            stored = conn.execute(
                "SELECT source_path, size FROM device_media_items WHERE device_id = ?", (device_id,)
            ).fetchall()
            return [{"source_path": r["source_path"], "size": int(r["size"] or 0)} for r in stored], None

        listing: list[dict[str, Any]] = []
        last_reason: str | None = None
        for root in _ALBUM_ROOTS:
            entries, root_reason = self._ls_dir(conn, device_id, root)
            if root_reason is not None:
                last_reason = root_reason
                continue
            files = [(f"{root}/{e['name']}", e["size"]) for e in entries if e["kind"] == "file"]
            dirs = [e for e in entries if e["kind"] == "dir"][:_MAX_ENUM_DIRS]
            for d in dirs:
                sub_entries, sub_reason = self._ls_dir(conn, device_id, f"{root}/{d['name']}")
                if sub_reason is not None:
                    continue
                files.extend(
                    (f"{root}/{d['name']}/{e['name']}", e["size"])
                    for e in sub_entries if e["kind"] == "file"
                )
            if files or dirs:
                listing = [{"source_path": source, "size": size} for source, size in files]
                break
        if not listing:
            # 枚举不到条目：如实降级（超时/离线/目录不存在/空目录），不伪造文件。
            return [], last_reason or "album_not_found"
        self._mark_enumerated(conn, device_id)
        return listing, None

    def _ls_dir(
        self, conn: sqlite3.Connection, device_id: str, path: str
    ) -> tuple[list[dict[str, Any]], str | None]:
        try:
            dev_row = self.devices.get_device(device_id)
        except ApiError:
            return [], "device_unavailable"
        if self.devices._is_offline(dev_row, _now()):
            return [], "offline"
        task_id = self.devices._insert_internal_task(
            device_id, "fs_list", {"path": path}, "媒体同步目录列举", internal="media_sync"
        )
        deadline = time.monotonic() + _ENUM_TIMEOUT_SEC / len(_ALBUM_ROOTS)
        task_row = self.devices._wait_task_terminal(task_id, deadline, _ENUM_POLL_SEC)
        if task_row is None:
            return [], "timeout"
        msg = str(task_row["result_msg"] or "")
        if msg.startswith("[platform] invalid"):
            return [], "response_rejected"
        entries = parse_listing(msg)
        if not entries:
            return [], "directory_not_found"
        return entries, None

    # —— 阶段 B：增量规划 ——

    def _plan(self, conn: sqlite3.Connection, device_id: str, listing: list[dict[str, Any]]) -> dict[str, int]:
        existing = {
            r["source_path"]: r for r in conn.execute(
                "SELECT * FROM device_media_items WHERE device_id = ?", (device_id,)
            ).fetchall()
        }
        pending = skipped = 0
        total_bytes = 0
        for entry in listing:
            source = entry["source_path"]
            size = int(entry["size"])
            root = self._safe_root(source)
            rel = _safe_rel_path(source, root)
            existing_row = existing.get(source)
            if existing_row is not None and existing_row["state"] == "synced" and int(existing_row["size"]) == size:
                continue  # 已归档且大小一致：幂等跳过
            if size > _MAX_FILE_BYTES:
                self._upsert_item(conn, device_id, source, rel, size, state="skipped", error="too_large")
                skipped += 1
                continue
            if total_bytes + size > _MAX_TOTAL_BYTES:
                self._upsert_item(conn, device_id, source, rel, size, state="skipped", error="budget_exceeded")
                skipped += 1
                continue
            if pending + skipped >= _MAX_FILES_PER_SYNC:
                self._upsert_item(conn, device_id, source, rel, size, state="skipped", error="file_limit")
                skipped += 1
                continue
            total_bytes += size
            self._upsert_item(conn, device_id, source, rel, size, state="pending", error="")
            pending += 1
        return {"pending": pending, "skipped": skipped, "total_bytes": total_bytes}

    @staticmethod
    def _safe_root(source_path: str) -> str:
        for root in _ALBUM_ROOTS:
            if source_path.startswith(root.rstrip("/") + "/"):
                return root
        return "/"

    def _upsert_item(
        self,
        conn: sqlite3.Connection,
        device_id: str,
        source: str,
        rel: str | None,
        size: int,
        state: str,
        error: str,
    ) -> None:
        name = source.rstrip("/").split("/")[-1]
        ext = name.rsplit(".", 1)[-1].upper() if "." in name else ""
        rel = rel or ""
        conn.execute(
            "INSERT INTO device_media_items (device_id, source_path, rel_path, file_name, ext, size,"
            " sha256, state, transfer_id, error, sync_at, last_seen_at)"
            " VALUES (?, ?, ?, ?, ?, ?, '', ?, 0, ?, 0, ?)"
            " ON CONFLICT(device_id, source_path) DO UPDATE SET rel_path = ?, file_name = ?, ext = ?,"
            " size = ?, state = ?, error = ?, last_seen_at = ?",
            (
                device_id, source, rel, name, ext, size, state, error, _now(),
                rel, name, ext, size, state, error, _now(),
            ),
        )

    # —— 阶段 C：创建上传传输 ——

    def _dispatch_pending(self, conn: sqlite3.Connection, device_id: str) -> dict[str, int]:
        pending_rows = conn.execute(
            "SELECT * FROM device_media_items WHERE device_id = ? AND state = 'pending' AND transfer_id = 0"
            " ORDER BY id ASC LIMIT ?",
            (device_id, _MAX_FILES_PER_SYNC),
        ).fetchall()
        created = 0
        for item in pending_rows:
            try:
                transfer = self.devices.create_transfer(
                    device_id=device_id,
                    direction="upload",
                    device_path=item["source_path"],
                    file_name=item["file_name"],
                    confirmed=True,
                    created_by="media-sync",
                )
                transfer_id = int(transfer["transfer"]["id"])
                conn.execute(
                    "UPDATE device_media_items SET transfer_id = ? WHERE id = ?", (transfer_id, item["id"])
                )
                created += 1
            except ApiError as exc:
                # 派发失败（如 SD 未挂载/路径不可用）：记失败项，避免永久卡在 pending 阻塞本轮收口。
                conn.execute(
                    "UPDATE device_media_items SET state = 'failed', error = ? WHERE id = ?",
                    (str(exc.message), item["id"]),
                )
        conn.commit()
        return {"new": created}

    # —— 阶段 D：在途传输收口归档 ——

    def _settle(self, conn: sqlite3.Connection, device_id: str) -> dict[str, int]:
        rows = conn.execute(
            "SELECT * FROM device_media_items WHERE device_id = ? AND transfer_id > 0", (device_id,)
        ).fetchall()
        active = failed = finalized = 0
        for item in rows:
            transfer = conn.execute(
                "SELECT * FROM device_transfers WHERE id = ? AND device_id = ?",
                (item["transfer_id"], device_id),
            ).fetchone()
            if transfer is None:
                conn.execute(
                    "UPDATE device_media_items SET state = 'failed', error = 'transfer_missing' WHERE id = ?",
                    (item["id"],),
                )
                failed += 1
                continue
            state = transfer["state"]
            if state == "done":
                self._finalize_item(conn, item, transfer)
                finalized += 1
            elif state in ("failed", "canceled"):
                conn.execute(
                    "UPDATE device_media_items SET state = 'failed', error = ? WHERE id = ?",
                    (str(transfer["error"] or "transfer_failed"), item["id"]),
                )
                failed += 1
            else:
                active += 1
        conn.commit()
        return {"active": active, "failed": failed, "finalized": finalized}

    def _finalize_item(self, conn: sqlite3.Connection, item: Mapping[str, Any], transfer: Mapping[str, Any]) -> None:
        try:
            staged, _name, size = self.devices.transfer_uploaded_file(item["transfer_id"], item["device_id"])
        except ApiError as exc:
            conn.execute(
                "UPDATE device_media_items SET state = 'failed', error = ? WHERE id = ?",
                (str(exc.message), item["id"]),
            )
            return
        archive_dir = self._archive_root(item["device_id"])
        rel = str(item["rel_path"] or item["file_name"])
        target = (archive_dir / rel).resolve()
        root = archive_dir.resolve()
        if root not in target.parents or not _NAME_RE.fullmatch(target.name):
            conn.execute(
                "UPDATE device_media_items SET state = 'failed', error = 'path_unsafe' WHERE id = ?",
                (item["id"],),
            )
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = staged.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        target.write_bytes(payload)
        conn.execute(
            "UPDATE device_media_items SET rel_path = ?, size = ?, sha256 = ?, state = 'synced',"
            " error = '', sync_at = ? WHERE id = ?",
            (rel, size, digest, _now(), item["id"]),
        )

    # —— 收口 / 失败 ——

    def _count_pending(self, conn: sqlite3.Connection, device_id: str) -> int:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM device_media_items WHERE device_id = ? AND state = 'pending'",
            (device_id,),
        ).fetchone()
        return int(row["n"])

    def _complete(self, conn: sqlite3.Connection, device_id: str, plan: dict[str, int], settled: dict[str, int]) -> None:
        now = _now()
        items = conn.execute(
            "SELECT state, size FROM device_media_items WHERE device_id = ?", (device_id,)
        ).fetchall()
        synced = sum(1 for i in items if i["state"] == "synced")
        bytes_total = sum(int(i["size"] or 0) for i in items if i["state"] == "synced")
        summary = {
            "enumerated": True,
            "synced": synced,
            "pending": plan["pending"],
            "skipped": plan["skipped"],
            "failed": settled["failed"],
            "total_bytes": bytes_total,
            "finished_at": now,
        }
        conn.execute(
            "UPDATE device_media_sync SET state = 'done', last_cursor = ?, last_sync_at = ?,"
            " last_summary = ?, pending_count = 0, error = '', updated_at = ? WHERE device_id = ?",
            (now, now, json.dumps(summary, ensure_ascii=False), now, device_id),
        )
        conn.commit()

    def _fail(self, conn: sqlite3.Connection, device_id: str, reason: str) -> None:
        conn.execute(
            "UPDATE device_media_sync SET state = 'failed', error = ?, pending_count = 0, updated_at = ?"
            " WHERE device_id = ?",
            (reason, _now(), device_id),
        )
        conn.commit()

    def _mark_enumerated(self, conn: sqlite3.Connection, device_id: str) -> None:
        row = self._row(conn, device_id)
        try:
            summary = dict(json.loads(str(row["last_summary"] or "{}")))
        except ValueError:
            summary = {}
        summary["enumerated"] = True
        conn.execute(
            "UPDATE device_media_sync SET last_summary = ?, updated_at = ? WHERE device_id = ?",
            (json.dumps(summary, ensure_ascii=False), _now(), device_id),
        )
        conn.commit()

    # —— HTTP 接口：清理平台归档副本（confirmed 门禁；绝不碰设备） ——

    def cleanup_archive(self, device_id: str, confirmed: Any, actor: str = "") -> dict[str, Any]:
        if not bool(confirmed):
            raise ApiError(400, "TSB_CONFIRM_REQUIRED", "清理平台归档副本须二次确认（confirmed=true）")
        with self._lock:
            conn = self._connect()
            try:
                self.devices.get_device(device_id)
                items = conn.execute(
                    "SELECT * FROM device_media_items WHERE device_id = ?", (device_id,)
                ).fetchall()
                archived = [i for i in items if i["state"] == "synced"]
                archive_dir = self._archive_root(device_id)
                removed = 0
                if archive_dir.is_dir():
                    shutil.rmtree(archive_dir, ignore_errors=True)
                    removed = len(archived)
                conn.execute("DELETE FROM device_media_items WHERE device_id = ?", (device_id,))
                now = _now()
                conn.execute(
                    "INSERT INTO device_media_sync (device_id, state, last_cursor, last_sync_at, last_summary,"
                    " pending_count, error, updated_at) VALUES (?, 'cleared', 0, 0, '{}', 0, '', ?)"
                    " ON CONFLICT(device_id) DO UPDATE SET state = 'cleared', last_cursor = 0,"
                    " last_sync_at = 0, last_summary = '{}', pending_count = 0, error = '', updated_at = ?",
                    (device_id, now, now),
                )
                conn.commit()
            finally:
                conn.close()
        _logger.info("平台媒体归档已清理：device=%s items=%d actor=%s", device_id, removed, actor)
        return {"removed": removed, "items": len(items), "note": "仅清理平台归档副本，未删除设备原文件"}

    # —— HTTP 接口：下载已归档素材（受控路径） ——

    def archived_file(self, device_id: str, item_id: int) -> tuple[Path, str, int]:
        self.devices.get_device(device_id)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM device_media_items WHERE id = ? AND device_id = ?",
                (item_id, device_id),
            ).fetchone()
            if row is None:
                raise ApiError(404, "TSB_MEDIA_ITEM_NOT_FOUND", "素材条目不存在或不属于该设备")
            if row["state"] != "synced":
                raise ApiError(409, "TSB_MEDIA_ITEM_NOT_READY", "素材尚未归档完成")
            archive_dir = self._archive_root(device_id).resolve()
            target = (archive_dir / str(row["rel_path"] or row["file_name"])).resolve()
            if archive_dir not in target.parents or not target.is_file():
                raise ApiError(404, "TSB_MEDIA_FILE_MISSING", "归档文件不存在")
            if os.path.islink(target):
                raise ApiError(404, "TSB_MEDIA_FILE_MISSING", "归档路径为符号链接，拒绝读取")
            return target, str(row["file_name"] or target.name), target.stat().st_size
        finally:
            conn.close()
