"""G3：设备媒体素材增量同步（平台侧最小闭环；docs/17 §G G3）。

职责边界（硬约束）：
- **设备端严格只读/下载**：复用既有 v47 `LS`（`fs_list` 内部任务）枚举相册目录，复用既有
  设备→平台 `upload` 传输通道拉取文件；不新增 sysmodule 命令、不写/删设备文件、不重启设备。
- **平台归档**：受控目录 ``data_dir/media-sync/<device_id>/``；清单与游标持久化在 SQLite，
  重启后恢复，不重复拉取；同设备同来源路径唯一，按大小判重，成功完成后才推进游标。
- **清理仅限平台归档副本**：须 ``confirmed=true`` 门禁并写审计；绝不删除设备原文件。
- **保守限流**：单文件大小、单同步文件数、总字节、枚举超时都有上限常量；同步运行中拒绝重复触发。

H2（docs/17 §H H2）：**分层异步枚举 + 后台分片推进**。相册为 ``年/月/日`` 多层结构，旧版一次性
递归全量 LS 在 60s 预算内被多年/月空目录拖到 timeout。现改为：
- 分层遍历：先只列顶层年目录，再按需逐月、逐日展开；每个目录一次独立 LS 请求；空目录列举一次
  即记入 visited 跳过，已确认不存在/无权限的目录记入 dead 缓存跳过。
- 分片推进：全量同步（不指定 subdir）在后台按片推进，每片（一次 ``advance_device`` tick）有独立
  墙钟预算与目录数上限；遍历队列/已访问/死目录/阶段与进度计数持久化在 ``walk_cursor``，可中断续跑，
  进程重启后凭游标恢复，不重复枚举、不重复下载（既有路径 + 大小判重保持）。
- 进度可观测：状态接口返回阶段、已枚举目录数、当前子目录、已见/已拉文件数与字节、游标，供前端消费。

状态机（``device_media_sync.state``）：``idle → running → done / failed``；清理后为 ``cleared``。
触发接口只落库 `running` 并起后台守护线程驱动，HTTP 立即返回（202），不阻塞在设备等待上；
后台线程随终态退出；``advance_all`` 作为进程重启/线程异常后的兜底恢复路径。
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

from .config import DEFAULT_ALBUM_ROOTS, Settings
from .db import connect
from .errors import ApiError

_logger = logging.getLogger("tsb.media_sync")

# —— 枚举与拉取上限（保守；常量口径，避免拖垮主循环/接口）——
# 相册候选根来自 settings（`media.album_roots`，默认 `DEFAULT_ALBUM_ROOTS`）；
# 同步开始时对候选根做一次只读探测，选中第一个存在的根作为本轮枚举起点。
_MAX_ENUM_DIRS = 20  # 相册根下最多逐层列举的子目录数
_MAX_FILES_PER_SYNC = 50
_MAX_FILE_BYTES = 64 * 1024 * 1024  # 单文件 64 MiB
_MAX_TOTAL_BYTES = 512 * 1024 * 1024  # 单同步总字节 512 MiB
_MAX_LIMIT = 50  # 请求 limit 参数硬上限（与单轮文件数上限同口径）
_ENUM_TIMEOUT_SEC = 60.0  # 整轮枚举参考预算（45–60s 区间，保守口径，门禁常量保留）
_ENUM_PER_CALL_SEC = 35.0  # 单次 LS 等待上限（设备异步通道实测 13–41s 回包）；片预算优先
_ENUM_TICK_SEC = 45.0  # 单分片（一次推进 tick）枚举墙钟预算；每片独立，不跨片累加（实测设备 LS 3–19s，需容纳 1–2 次 LS）
_ENUM_TICK_DIRS = 6  # 单分片最多展开的目录层数（超出留到下一片，游标续跑）
_ENUM_POLL_SEC = 1.0
# 确认目录不存在/无权限的根目录记入摘要缓存，后续枚举不再慢速探测（清理后失效）。
_DEAD_ROOT_REASONS = ("directory_not_found", "permission_denied")
_DRIVER_POLL_SEC = 2.0  # 后台驱动线程两轮推进之间的间隔

_ITEM_STATES = ("pending", "synced", "skipped", "failed")

_NAME_RE = re.compile(r"^[^/\\\x00-\x1f]+$")
# LS 回包条目：`D <name>` 目录 / `F <name> <size>` 文件；END 收尾（与前端 parseListing 同口径）。
_ENTRY_RE = re.compile(r"^([DF])\s+(.*?)(?:\s+(-?\d+))?$")
# 设备侧目录不存在/权限拒绝的回包特征（ERR 行 / 常见 errno 十六进制）。
_NOT_FOUND_RE = re.compile(r"\b(0x202|ENOENT|NOT FOUND|NOENT)\b", re.I)
_DENIED_RE = re.compile(r"\b(0x203|EACCES|PERMISSION|DENIED)\b", re.I)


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


def _validate_subdir(subdir: str) -> str | None:
    """规范化相册子目录（相对任一相册根）；非法/穿越/绝对路径返回 None。

    返回空串表示未指定子目录（枚举相册根）。分隔符统一为 ``/``，拒绝 ``..``、
    `.`、空段与非法字符；不接受绝对路径。
    """
    s = str(subdir or "").strip()
    if not s:
        return ""
    if s.startswith("/") or s.startswith("\\"):
        return None
    segs = [seg for seg in s.replace("\\", "/").split("/") if seg not in ("", ".")]
    if any(seg == ".." for seg in segs):
        return None
    for seg in segs:
        if not _NAME_RE.fullmatch(seg):
            return None
    return "/".join(segs)


def _normalize_limit(raw: Any) -> int:
    """校验并夹紧请求 limit；未给默认单轮上限，越界/非法抛 400。"""
    if raw is None or raw == "":
        return _MAX_FILES_PER_SYNC
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        raise ApiError(400, "TSB_INVALID_REQUEST", "limit 须为 1–50 的整数") from None
    if limit < 1 or limit > _MAX_LIMIT:
        raise ApiError(400, "TSB_INVALID_REQUEST", f"limit 须在 1–{_MAX_LIMIT} 之间")
    return limit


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


def _rel_of_path(path: str, roots: tuple[str, ...]) -> str:
    """绝对路径折算为相对相册根的展示路径（当前子目录进度文案用）。"""
    for root in roots:
        prefix = root.rstrip("/") + "/"
        if path.startswith(prefix):
            return path[len(prefix):]
    return path


def _join_root(root: str, subdir: str) -> str:
    """把子目录拼到相册根下；空 subdir 时原样返回根。"""
    return f"{root}/{subdir}".rstrip("/") if subdir else root


def _new_walk(mode: str, bases: list[str], started_at: int) -> dict[str, Any]:
    """初始化分层遍历游标（H2）：queue 待展开目录，visited/dead/failed_dirs 为跳过/失败集合。

    ``album_root`` 为探测命中的相册根（空串表示尚未探测）；``candidate_dead`` 为探测确认
    不可用的候选根（不计入 ``dead`` / ``dead_dirs``，仅作为回落候选排除项）。
    """
    return {
        "initialized": True,
        "mode": mode,
        "bases": list(bases),
        "queue": list(bases),
        "visited": [],
        "dead": [],
        "known_empty": [],
        "failed_dirs": [],
        "attempts": {},
        "stage": "enumerating",
        "dirs_enumerated": 0,
        "current_subdir": "",
        "files_seen": 0,
        "started_at": started_at,
        "last_reason": "",
        "album_root": "",
        "candidate_dead": [],
    }


_WALK_KEYS = tuple(_new_walk("full", [], 0).keys())


class MediaSyncService:
    """设备媒体素材增量同步：枚举 → 去重规划 → 复用传输通道拉取 → 归档落清单。"""

    def __init__(self, settings: Settings, devices: Any, notifier: Any | None = None) -> None:
        self.settings = settings
        self.devices = devices
        self.notifier = notifier
        self._lock = threading.RLock()
        self._driver_lock = threading.Lock()
        self._driver_threads: dict[str, threading.Thread] = {}
        self._auto_driver = True  # 单测可置 False 关闭后台驱动线程，保持推进步骤确定

    # —— 基础工具 ——

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    def _archive_root(self, device_id: str) -> Path:
        return self.settings.data_dir / "media-sync" / device_id

    def _candidate_roots(self) -> tuple[str, ...]:
        """配置的相册候选根（探测顺序）；配置缺失/非法时回退默认。"""
        roots = tuple(self.settings.album_roots or DEFAULT_ALBUM_ROOTS)
        return roots or tuple(DEFAULT_ALBUM_ROOTS)

    def _candidate_dead(self, row: Any) -> list[str]:
        roots = self._summary(row).get("album_unavailable")
        return [str(x) for x in roots] if isinstance(roots, list) else []

    def _row(self, conn: sqlite3.Connection, device_id: str) -> Any:
        return conn.execute(
            "SELECT * FROM device_media_sync WHERE device_id = ?", (device_id,)
        ).fetchone()

    @staticmethod
    def _summary(row: Any) -> dict[str, Any]:
        if row is None:
            return {}
        try:
            return dict(json.loads(str(row["last_summary"] or "{}")))
        except ValueError:
            return {}

    def _params(self, row: Any) -> dict[str, Any]:
        summary = self._summary(row)
        return {
            "subdir": str(summary.get("subdir") or ""),
            "limit": int(summary.get("limit") or _MAX_FILES_PER_SYNC),
        }

    def _dead_roots(self, row: Any) -> list[str]:
        roots = self._summary(row).get("dead_roots")
        return [str(x) for x in roots] if isinstance(roots, list) else []

    def _persist_summary(self, conn: sqlite3.Connection, device_id: str, summary: dict[str, Any]) -> None:
        conn.execute(
            "UPDATE device_media_sync SET last_summary = ?, updated_at = ? WHERE device_id = ?",
            (json.dumps(summary, ensure_ascii=False), _now(), device_id),
        )

    # —— 分层遍历游标（H2：队列 / 已访问 / 死目录 / 阶段与进度计数，持久化可续跑） ——

    def _load_walk(self, row: Any) -> dict[str, Any]:
        if row is None:
            return _new_walk("full", [], 0)
        try:
            raw = json.loads(str(row["walk_cursor"] or "{}"))
        except (ValueError, KeyError):
            raw = {}
        walk = _new_walk("full", [], 0)
        if isinstance(raw, dict):
            for key in _WALK_KEYS:
                if key in raw:
                    walk[key] = raw[key]
        return walk

    def _save_walk(self, conn: sqlite3.Connection, device_id: str, walk: dict[str, Any]) -> None:
        conn.execute(
            "UPDATE device_media_sync SET walk_cursor = ?, updated_at = ? WHERE device_id = ?",
            (json.dumps(walk, ensure_ascii=False), _now(), device_id),
        )

    def _is_running(self, device_id: str) -> bool:
        conn = self._connect()
        try:
            row = self._row(conn, device_id)
        finally:
            conn.close()
        return row is not None and str(row["state"]) == "running"

    def _has_live_driver(self, device_id: str) -> bool:
        with self._driver_lock:
            existing = self._driver_threads.get(device_id)
            return existing is not None and existing.is_alive()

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
        walk = self._load_walk(row)
        state = "idle" if row is None else str(row["state"])
        started_at = int(walk.get("started_at") or 0)
        elapsed_sec = max(0, _now() - started_at) if state == "running" and started_at else 0
        stage = "idle" if row is None else (walk.get("stage") or state)
        progress = {
            "stage": stage,
            "dirs_enumerated": int(walk.get("dirs_enumerated") or 0),
            "dirs_queued": len(walk.get("queue") or []),
            "current_subdir": str(walk.get("current_subdir") or ""),
            "files_seen": int(walk.get("files_seen") or 0),
            "files_pulled": counts["synced"],
            "bytes_pulled": total_bytes,
            "cursor": 0 if row is None else int(row["last_cursor"] or 0),
            "started_at": started_at,
            "elapsed_sec": elapsed_sec,
            "dead_dirs": len(walk.get("dead") or []),
            "failed_dirs": len(walk.get("failed_dirs") or []),
        }
        return {
            "device_id": "" if row is None else row["device_id"],
            "state": state,
            "queued": row is not None and str(row["state"]) == "running",
            "stage": stage,
            "progress": progress,
            "last_cursor": 0 if row is None else int(row["last_cursor"] or 0),
            "last_sync_at": 0 if row is None else int(row["last_sync_at"] or 0),
            "pending_count": 0 if row is None else int(row["pending_count"] or 0),
            "error": "" if row is None else str(row["error"] or ""),
            "subdir": self._params(row)["subdir"],
            "limit": self._params(row)["limit"],
            "summary": summary,
            "album_root": str(walk.get("album_root") or summary.get("album_root") or ""),
            "album_roots": list(self._candidate_roots()),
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

    def start_sync(
        self,
        device_id: str,
        actor: str = "",
        subdir: str = "",
        limit: Any = None,
    ) -> dict[str, Any]:
        subdir_norm = _validate_subdir(subdir)
        if subdir_norm is None:
            raise ApiError(400, "TSB_INVALID_REQUEST", "subdir 含非法字符或路径穿越段")
        limit_norm = _normalize_limit(limit)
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
                prev_summary = self._summary(row)
                candidates = self._candidate_roots()
                # 新一轮：清掉上一轮遗留的 pending/failed 标记（已 synced 的清单保留，供增量判重）。
                conn.execute(
                    "UPDATE device_media_items SET state = CASE WHEN state = 'synced' THEN state ELSE 'pending' END,"
                    " error = '', transfer_id = 0 WHERE device_id = ? AND state != 'synced'",
                    (device_id,),
                )
                summary = {
                    "subdir": subdir_norm,
                    "limit": limit_norm,
                    "started_at": now,
                    "album_roots": list(candidates),
                }
                prev_dead = self._dead_roots(row)
                if prev_dead:
                    summary["dead_roots"] = prev_dead
                prev_unavailable = self._candidate_dead(row)
                if prev_unavailable:
                    summary["album_unavailable"] = prev_unavailable
                prev_album_root = str(prev_summary.get("album_root") or "")
                if prev_album_root:
                    summary["album_root"] = prev_album_root
                summary_json = json.dumps(summary, ensure_ascii=False)
                if prev_album_root and prev_album_root in candidates:
                    bases = [_join_root(prev_album_root, subdir_norm)]
                else:
                    bases = [_join_root(root, subdir_norm) for root in candidates]
                walk = _new_walk("pinned" if subdir_norm else "full", bases, now)
                walk["dead"] = list(prev_dead)
                walk["candidate_dead"] = list(prev_unavailable)
                if prev_album_root:
                    walk["album_root"] = prev_album_root
                prev_empty = prev_summary.get("known_empty")
                walk["known_empty"] = [str(x) for x in prev_empty] if isinstance(prev_empty, list) else []
                walk_json = json.dumps(walk, ensure_ascii=False)
                conn.execute(
                    "INSERT INTO device_media_sync (device_id, state, last_cursor, last_sync_at, last_summary,"
                    " walk_cursor, pending_count, error, updated_at)"
                    " VALUES (?, 'running', ?, ?, ?, ?, 0, '', ?)"
                    " ON CONFLICT(device_id) DO UPDATE SET state = 'running', error = '',"
                    " last_summary = ?, walk_cursor = ?, pending_count = 0, updated_at = ?",
                    (device_id, now, now, summary_json, walk_json, now,
                     summary_json, walk_json, now),
                )
                conn.commit()
            finally:
                conn.close()
        self._kick_driver(device_id)
        _logger.info("媒体同步已触发：device=%s actor=%s subdir=%s limit=%d",
                     device_id, actor, subdir_norm, limit_norm)
        return self.get_status(device_id)

    # —— 后台驱动线程 ——

    def _kick_driver(self, device_id: str) -> None:
        """起后台守护线程驱动一轮同步；同设备已有在途线程则不重复起。"""
        if not self._auto_driver:
            return
        with self._driver_lock:
            existing = self._driver_threads.get(device_id)
            if existing is not None and existing.is_alive():
                return

            def _run() -> None:
                try:
                    while self._is_running(device_id):
                        self.advance_device(device_id)
                        if self._is_running(device_id):
                            time.sleep(_DRIVER_POLL_SEC)
                except Exception:  # noqa: BLE001 —— 后台驱动异常不得拖垮进程
                    _logger.exception("media sync driver failed: device=%s", device_id)
                finally:
                    with self._driver_lock:
                        self._driver_threads.pop(device_id, None)

            thread = threading.Thread(
                target=_run, name=f"tsb-media-sync-{device_id}", daemon=True
            )
            self._driver_threads[device_id] = thread
            thread.start()

    # —— 后台 tick：推进一轮同步（兜底恢复路径） ——

    def advance_all(self) -> None:
        """后台循环调用：对所有 running 且无在途驱动线程的设备各推进一轮（幂等、可中断恢复）。"""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT device_id FROM device_media_sync WHERE state = 'running'"
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            if self._has_live_driver(row["device_id"]):
                continue  # 已有后台线程驱动，兜底路径不重复抢锁推进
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
                params = self._params(row)
                walk = self._load_walk(row)
                if not walk.get("initialized"):
                    walk = self._init_walk(conn, device_id, params, row)
                # 阶段 A：分层异步枚举（本分片独立预算，游标续跑）。
                outcome = self._walk_tick(conn, device_id, row, params, walk)
                if outcome == "fail":
                    self._fail(conn, device_id, walk["last_reason"])
                    return
                if outcome == "empty":
                    self._complete(conn, device_id, {"active": 0, "failed": 0})
                    return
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
                # 队列排空且在途/待拉取全部收口后完成并推进游标。
                if pending == 0 and settled["active"] == 0 and not walk["queue"]:
                    self._complete(conn, device_id, settled)
            finally:
                conn.close()

    # —— 阶段 A：分层遍历（年 → 月 → 日；每目录独立 LS，分片预算 + 游标持久化） ——

    def _resolve_album_root(
        self,
        conn: sqlite3.Connection,
        device_id: str,
        row: Any,
        walk: dict[str, Any],
        deadline: float,
    ) -> str:
        """探测候选根并选中第一个存在的根；返回 ``ok`` / ``fail``。

        - 游标已落 ``album_root`` 且仍在候选内：重启/新一轮直接复用，不再探测失效候选。
        - 候选根一次只读 ``fs_list``；确认不存在/无权限记入 ``candidate_dead``（不计入
          ``dead_dirs``），瞬时失败不堵死后续候选，全部瞬时失败才收口失败。
        - 选中根与候选清单写入 summary（``album_root`` / ``album_roots`` /
          ``album_unavailable``），后续分片与重启恢复都以该根为起点。
        """
        candidates = self._candidate_roots()
        subdir = str(self._params(row).get("subdir") or "")
        persisted = str(walk.get("album_root") or "")
        summary = self._summary(row)
        if persisted and persisted in candidates:
            base = _join_root(persisted, subdir)
            walk["album_root"] = persisted
            walk["bases"] = [base]
            walk["queue"] = [base]
            summary.setdefault("album_root", persisted)
            summary["album_roots"] = list(candidates)
            self._persist_summary(conn, device_id, summary)
            return "ok"
        unavailable = set(walk.get("candidate_dead") or [])
        transient = ""
        last_dead_reason = ""
        selected = ""
        selected_entries: list[dict[str, Any]] = []
        for root in candidates:
            if root in unavailable:
                continue
            base = _join_root(root, subdir)
            entries, reason = self._ls_dir(conn, device_id, base, deadline)
            if reason is None:
                selected = root
                selected_entries = entries
                break
            if reason in _DEAD_ROOT_REASONS:
                last_dead_reason = reason
                if root not in unavailable:
                    walk["candidate_dead"].append(root)
                    unavailable.add(root)
                continue
            transient = reason
        if not selected:
            walk["last_reason"] = transient or last_dead_reason or "directory_not_found"
            return "fail"
        walk["album_root"] = selected
        base = _join_root(selected, subdir)
        walk["bases"] = [base]
        walk["queue"] = [base]
        summary["album_root"] = selected
        summary["album_roots"] = list(candidates)
        summary["album_unavailable"] = list(walk["candidate_dead"])
        self._persist_summary(conn, device_id, summary)
        # 复用探测回包直接完成基目录枚举，避免对相册根再发一次 LS。
        self._enumerate_base(conn, device_id, row, walk, base, selected_entries)
        return "ok"

    def _enumerate_base(
        self,
        conn: sqlite3.Connection,
        device_id: str,
        row: Any,
        walk: dict[str, Any],
        base: str,
        entries: list[dict[str, Any]],
    ) -> None:
        """探测命中后，把根目录这一层的回包并入游标（访问集/计划/子目录入队）。"""
        visited_set = set(walk["visited"])
        visited_set.add(base)
        walk["visited"].append(base)
        walk["dirs_enumerated"] += 1
        files = [e for e in entries if e["kind"] == "file"]
        if files:
            walk["current_subdir"] = _rel_of_path(base, tuple(self._candidate_roots()))
        dirs = [e for e in entries if e["kind"] == "dir"][:_MAX_ENUM_DIRS]
        planned = [
            {"source_path": f"{base}/{entry['name']}", "size": entry["size"]} for entry in files
        ]
        if planned:
            self._plan(conn, device_id, planned, int(self._params(row)["limit"]))
        if not files and not dirs:
            walk["known_empty"].append(base)
        walk["queue"] = []
        for entry in reversed(dirs):
            child = f"{base}/{entry['name']}"
            if child not in visited_set:
                walk["queue"].insert(0, child)
        walk["files_seen"] = self._count_items(conn, device_id)

    def _mark_candidate_dead(self, walk: dict[str, Any], path: str) -> None:
        """把与失效路径同前缀的候选根记入 ``candidate_dead``（候选不可用，不计入 dead_dirs）。"""
        for root in self._candidate_roots():
            if path == root or path.startswith(root.rstrip("/") + "/"):
                if root not in walk["candidate_dead"]:
                    walk["candidate_dead"].append(root)
                return

    def _fallback_root(self, walk: dict[str, Any]) -> str:
        """当前选中根失效后，下一个未被标记不可用的候选根；无则空串。"""
        unavailable = set(walk.get("candidate_dead") or [])
        current = str(walk.get("album_root") or "")
        for root in self._candidate_roots():
            if root != current and root not in unavailable:
                return root
        return ""

    def _init_walk(
        self,
        conn: sqlite3.Connection,
        device_id: str,
        params: dict[str, Any],
        row: Any,
    ) -> dict[str, Any]:
        subdir = str(params.get("subdir") or "")
        candidates = self._candidate_roots()
        bases = [_join_root(root, subdir) for root in candidates]
        walk = _new_walk("pinned" if subdir else "full", bases, _now())
        walk["dead"] = self._dead_roots(row)
        walk["candidate_dead"] = self._candidate_dead(row)
        prev_album_root = str(self._summary(row).get("album_root") or "")
        if prev_album_root:
            walk["album_root"] = prev_album_root
        known_empty = self._summary(row).get("known_empty")
        walk["known_empty"] = [str(x) for x in known_empty] if isinstance(known_empty, list) else []
        self._save_walk(conn, device_id, walk)
        return walk

    def _walk_tick(
        self,
        conn: sqlite3.Connection,
        device_id: str,
        row: Any,
        params: dict[str, Any],
        walk: dict[str, Any],
    ) -> str:
        """展开本分片预算内的目录；返回 ``continue`` / ``empty`` / ``fail``。

        - 每目录一次独立 LS；空目录列举一次即入 visited，不再回扫；死目录入 dead 缓存跳过。
        - 本分片受 ``_ENUM_TICK_DIRS`` 目录数与 ``_ENUM_TICK_SEC`` 墙钟双预算限制；超出留到下一片。
        - 基目录（相册根 / pinned 子目录）失败直接收口失败；其余目录失败记入 failed_dirs 续跑。
        """
        if walk["stage"] != "enumerating":
            return "continue"
        limit = int(params["limit"])
        subdir = str(params.get("subdir") or "")
        dead_set = set(walk["dead"])
        visited_set = set(walk["visited"])
        empty_set = set(walk["known_empty"])
        bases = set(walk.get("bases") or [])
        tick_deadline = time.monotonic() + _ENUM_TICK_SEC
        if not walk.get("album_root"):
            resolved = self._resolve_album_root(conn, device_id, row, walk, tick_deadline)
            if resolved == "fail":
                self._save_walk(conn, device_id, walk)
                return "fail"
            bases = set(walk.get("bases") or [])
        expanded = 0
        new_entries: list[dict[str, Any]] = []
        transient_reason = str(walk.get("last_reason") or "")
        while walk["queue"] and expanded < _ENUM_TICK_DIRS and time.monotonic() < tick_deadline:
            path = walk["queue"].pop(0)
            if path in visited_set or path in dead_set or path in empty_set:
                continue
            entries, reason = self._ls_dir(conn, device_id, path, tick_deadline)
            if reason in _DEAD_ROOT_REASONS and path in bases:
                # 选中根失效：记入候选不可用并回落下一个候选根；无候选可回落再按死目录收口。
                self._mark_candidate_dead(walk, path)
                next_root = self._fallback_root(walk)
                if next_root:
                    walk["album_root"] = next_root
                    nbase = _join_root(next_root, subdir)
                    walk["bases"] = [nbase]
                    walk["queue"].insert(0, nbase)
                    summary = self._summary(self._row(conn, device_id))
                    summary["album_root"] = next_root
                    summary["album_unavailable"] = list(walk["candidate_dead"])
                    self._persist_summary(conn, device_id, summary)
                    continue
            if reason in _DEAD_ROOT_REASONS:
                walk["dead"].append(path)
                dead_set.add(path)
            if reason is not None:
                # 瞬时失败（timeout/device_error/response_rejected 等）在游标里记一次尝试并重新入队，
                # 由后续分片（或同一分片余量）再试一轮；连续两次仍失败才记入 failed_dirs 隔离。
                # 真实「不存在/无权限」不重试；基目录失败同样先记原因再探测备选根。
                attempts = walk.setdefault("attempts", {})
                attempt = int(attempts.get(path, 0)) + 1
                attempts[path] = attempt
                if attempt <= 2:
                    walk["queue"].append(path)
                elif path not in walk["failed_dirs"]:
                    walk["failed_dirs"].append(path)
                transient_reason = reason
                walk["last_reason"] = reason
                continue
            visited_set.add(path)
            walk["visited"].append(path)
            walk["dirs_enumerated"] += 1
            files = [e for e in entries if e["kind"] == "file"]
            if files:
                walk["current_subdir"] = _rel_of_path(path, tuple(self._candidate_roots()))
            dirs = [e for e in entries if e["kind"] == "dir"][:_MAX_ENUM_DIRS]
            for entry in files:
                new_entries.append(
                    {"source_path": f"{path}/{entry['name']}", "size": entry["size"]}
                )
            if not files and not dirs:
                # 真实空目录：记入 known_empty 缓存，后续轮次不再慢速回扫。
                walk["known_empty"].append(path)
                empty_set.add(path)
            if path in bases:
                # 主基目录有回应后，其余备选相册根不再探测（旧口径：首个 productive 基目录收口）。
                walk["queue"] = [q for q in walk["queue"] if q not in bases]
            for child_dir in reversed(dirs):
                child = f"{path}/{child_dir['name']}"
                if child not in visited_set and child not in dead_set and child not in empty_set:
                    walk["queue"].insert(0, child)  # DFS：先深入年/月/日，再回退到兄弟目录
            expanded += 1
        if new_entries:
            self._plan(conn, device_id, new_entries, limit)
        walk["files_seen"] = self._count_items(conn, device_id)
        if walk["dead"] or walk["known_empty"]:
            summary = self._summary(self._row(conn, device_id))
            summary["dead_roots"] = walk["dead"]
            summary["known_empty"] = walk["known_empty"]
            self._persist_summary(conn, device_id, summary)
        self._save_walk(conn, device_id, walk)
        if walk["queue"]:
            return "continue"
        # 枚举排空：区分真实空目录（0 素材正常完成）与目录全部失败（如实降级）。
        if walk["files_seen"] == 0:
            if transient_reason or walk["failed_dirs"]:
                walk["last_reason"] = transient_reason or "device_error"
                self._save_walk(conn, device_id, walk)
                return "fail"
            return "empty"
        walk["stage"] = "dispatching"
        self._save_walk(conn, device_id, walk)
        return "continue"

    def _count_items(self, conn: sqlite3.Connection, device_id: str) -> int:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM device_media_items WHERE device_id = ?", (device_id,)
        ).fetchone()
        return int(row["n"])

    def _ls_dir(
        self,
        conn: sqlite3.Connection,
        device_id: str,
        path: str,
        enum_deadline: float,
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
        per_call = min(enum_deadline, time.monotonic() + _ENUM_PER_CALL_SEC)
        task_row = self.devices._wait_task_terminal(task_id, per_call, _ENUM_POLL_SEC)
        if task_row is None:
            # 截止后回查：任务可能刚进入终态失败（目录不存在/权限），不要一律记 timeout。
            task_row = conn.execute(
                "SELECT * FROM device_tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if task_row is None or str(task_row["state"]) not in ("done", "failed"):
                return [], "timeout"
        return self._classify_ls(task_row)

    @staticmethod
    def _classify_ls(task_row: sqlite3.Row) -> tuple[list[dict[str, Any]], str | None]:
        msg = str(task_row["result_msg"] or "")
        state = str(task_row["state"])
        if msg.startswith("[platform] invalid"):
            return [], "response_rejected"
        if _DENIED_RE.search(msg):
            return [], "permission_denied"
        if state == "failed":
            if _NOT_FOUND_RE.search(msg) or msg.lstrip().startswith("ERR"):
                return [], "directory_not_found"
            return [], "device_error"
        entries = parse_listing(msg)
        if not entries:
            # 无条目：先区分目录不存在/权限拒绝（ERR 特征）与真实空目录。
            if _NOT_FOUND_RE.search(msg) or msg.lstrip().startswith("ERR"):
                return [], "directory_not_found"
            return [], None  # 空目录：不算失败，交给上层汇总
        return entries, None

    # —— 阶段 B：增量规划 ——

    def _plan(
        self,
        conn: sqlite3.Connection,
        device_id: str,
        listing: list[dict[str, Any]],
        limit: int,
    ) -> dict[str, int]:
        existing = {
            r["source_path"]: r for r in conn.execute(
                "SELECT * FROM device_media_items WHERE device_id = ?", (device_id,)
            ).fetchall()
        }
        pending = skipped = 0
        total_bytes = 0
        effective_limit = min(limit, _MAX_FILES_PER_SYNC)
        for entry in listing:
            source = entry["source_path"]
            size = int(entry["size"])
            root = self._safe_root(source, self._candidate_roots())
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
            if pending >= effective_limit:
                self._upsert_item(conn, device_id, source, rel, size, state="skipped", error="file_limit")
                skipped += 1
                continue
            total_bytes += size
            self._upsert_item(conn, device_id, source, rel, size, state="pending", error="")
            pending += 1
        return {"pending": pending, "skipped": skipped, "total_bytes": total_bytes}

    @staticmethod
    def _safe_root(source_path: str, roots: tuple[str, ...]) -> str:
        for root in roots:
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

    def _complete(self, conn: sqlite3.Connection, device_id: str, settled: dict[str, int]) -> None:
        now = _now()
        items = conn.execute(
            "SELECT state, size FROM device_media_items WHERE device_id = ?", (device_id,)
        ).fetchall()
        by_state = {state: 0 for state in _ITEM_STATES}
        bytes_total = 0
        for item in items:
            by_state[item["state"]] += 1
            if item["state"] == "synced":
                bytes_total += int(item["size"] or 0)
        prev = self._row(conn, device_id)
        summary = self._summary(prev)
        summary.setdefault("subdir", "")
        summary.setdefault("limit", _MAX_FILES_PER_SYNC)
        summary.update({
            "enumerated": True,
            "synced": by_state["synced"],
            "pending": by_state["pending"],
            "skipped": by_state["skipped"],
            "failed": by_state["failed"],
            "total_bytes": bytes_total,
            "finished_at": now,
        })
        walk = self._load_walk(prev)
        walk["stage"] = "done"
        walk["files_seen"] = len(items)
        conn.execute(
            "UPDATE device_media_sync SET state = 'done', last_cursor = ?, last_sync_at = ?,"
            " last_summary = ?, walk_cursor = ?, pending_count = 0, error = '', updated_at = ?"
            " WHERE device_id = ?",
            (now, now, json.dumps(summary, ensure_ascii=False),
             json.dumps(walk, ensure_ascii=False), now, device_id),
        )
        conn.commit()

    def _fail(self, conn: sqlite3.Connection, device_id: str, reason: str) -> None:
        prev = self._row(conn, device_id)
        walk = self._load_walk(prev)
        walk["stage"] = "failed"
        walk["last_reason"] = reason
        conn.execute(
            "UPDATE device_media_sync SET state = 'failed', error = ?, walk_cursor = ?, pending_count = 0,"
            " updated_at = ? WHERE device_id = ?",
            (reason, json.dumps(walk, ensure_ascii=False), _now(), device_id),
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
                    " walk_cursor, pending_count, error, updated_at)"
                    " VALUES (?, 'cleared', 0, 0, '{}', '{}', 0, '', ?)"
                    " ON CONFLICT(device_id) DO UPDATE SET state = 'cleared', last_cursor = 0,"
                    " last_sync_at = 0, last_summary = '{}', walk_cursor = '{}', pending_count = 0,"
                    " error = '', updated_at = ?",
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
