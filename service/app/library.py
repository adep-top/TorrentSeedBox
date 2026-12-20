"""自建游戏库（S7）：上传/指定本地文件夹 → 生成 torrent + 磁力 → 做种 → 写入游戏目录（可编辑详情与截图）。

- 本地目录：只允许 `data/` 下已存在的目录/文件（与导入做种同一口径），浏览接口逐级列出目录；
- 上传：分片追加（PUT chunk，带 offset）到 `data/library/.uploads/<id>.part`，完成后原子移动到
  `data/library/<folder>/<rel_path>`；单文件大小不设硬上限，仅受磁盘剩余空间（bt.min_free_space_gb）约束；
- 制种：纯 Python `torrent_builder` 在后台线程执行并上报进度；.torrent 存 `state/torrents/<btih>.torrent`，
  任务以 seed_mode 直接做种（`notes=library:<root_name>`），并写入自建游戏（magnet/btih/大小）；
- 自建游戏存 `games` 表（is_custom=1、id 从 1e9 起），归属隐藏源 `custom://library`，上游聚合重建时保留；
- 封面/截图上传后压缩为 WebP 存 `data/library/media/<uuid>.webp`，公开路由 `/media/custom/<file>` 提供访问，
  发布目录时自动改写为 public_base_url 绝对地址。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Mapping

from .catalog import (
    CUSTOM_GAME_ID_BASE,
    CatalogService,
    clean_title,
    parse_size_text,
)
from .config import Settings
from .db import connect, read_setting
from .errors import ApiError
from .media import process_image
from .publish import PublishService
from .tasks import TaskService, parse_btih
from .torrent_builder import (
    TorrentBuildCancelled,
    TorrentBuildError,
    BuiltTorrent,
    build_torrent,
    format_size_text,
)
from .trackers import DEFAULT_PUBLIC_TRACKERS, normalize_tracker_list

logger = logging.getLogger("tsb.library")

MAX_CHUNK_BYTES = 16 * 1024 * 1024
MAX_UPLOAD_FILES_HINT = 50000
MAX_CUSTOM_SIZE_BYTES = 24 * 1024 * 1024
CUSTOM_MEDIA_NAME_RE = re.compile(r"^[a-f0-9]{32}\.webp$")
BTIH_RE = re.compile(r"^[0-9a-f]{40}$")
CUSTOM_MEDIA_PREFIX = "/media/custom/"
IGNORED_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
IMAGE_KINDS = {"cover": 800, "screenshot": 1600}
MAX_SCREENSHOTS = 24
_FOLDER_BAD_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_TEXT_FIELD_LIMITS = {
    "description": 20000,
    "developer": 200,
    "publisher": 200,
    "genre": 120,
    "year": 20,
    "image_format": 60,
    "interface_lang": 120,
    "voice_lang": 120,
    "multiplayer": 120,
    "version": 80,
}
_TITLE_MAX = 300
_TITLES_MAX = 20


def _now() -> int:
    return int(time.time())


def sanitize_folder_name(raw: str, fallback: str = "game") -> str:
    cleaned = _FOLDER_BAD_RE.sub("_", str(raw or "")).strip().strip(".")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned or cleaned in (".", ".."):
        cleaned = fallback
    return cleaned[:120]


def _is_ignored_name(name: str) -> bool:
    return name in IGNORED_NAMES or name.startswith("._")


class LibraryService:
    def __init__(
        self,
        settings: Settings,
        tasks: TaskService,
        catalog: CatalogService,
        publish: PublishService | None = None,
    ) -> None:
        self.settings = settings
        self.tasks = tasks
        self.catalog = catalog
        self.publish = publish
        self._jobs: dict[str, dict[str, Any]] = {}
        self._jobs_lock = threading.Lock()
        self._upload_lock = threading.Lock()

    # —— 基础路径 ——

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    def _data_root(self) -> Path:
        return self.settings.data_root.resolve()

    def _data_dir(self) -> Path:
        return self.settings.data_dir.resolve()

    def _library_dir(self) -> Path:
        return self.settings.data_dir / "library"

    def _media_dir(self) -> Path:
        directory = self._library_dir() / "media"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _uploads_dir(self) -> Path:
        directory = self._library_dir() / ".uploads"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _torrent_dir(self) -> Path:
        directory = self.settings.state_dir / "torrents"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _relative(self, path: Path) -> str:
        return path.resolve(strict=False).relative_to(self._data_root()).as_posix()

    def _resolve_data_path(self, raw: Any, *, allow_data_root: bool = False) -> tuple[Path, str]:
        if not isinstance(raw, str) or not raw.strip():
            raise ApiError(400, "TSB_LIBRARY_PATH_INVALID", "path 须为非空字符串")
        text = raw.strip().replace("\\", "/")
        candidate = Path(text)
        if not candidate.is_absolute():
            candidate = self.settings.data_root / candidate
        resolved = candidate.resolve(strict=False)
        data_dir = self._data_dir()
        if resolved == data_dir:
            if not allow_data_root:
                raise ApiError(400, "TSB_LIBRARY_PATH_INVALID", "不能直接选择 data/ 根目录，请选择其子目录")
        elif data_dir not in resolved.parents:
            raise ApiError(
                400,
                "TSB_LIBRARY_PATH_INVALID",
                f"路径须位于数据目录 data/ 下（path={text}）",
            )
        return resolved, self._relative(resolved)

    def _ensure_inside_data(self, target: Path) -> Path:
        resolved = target.resolve(strict=False)
        data_dir = self._data_dir()
        if data_dir not in resolved.parents:
            raise ApiError(400, "TSB_LIBRARY_PATH_INVALID", "目标路径越界")
        return resolved

    def _ensure_disk_space(self, extra_bytes: int = 0) -> None:
        conn = self._connect()
        try:
            raw = read_setting(conn, "bt.min_free_space_gb")
        finally:
            conn.close()
        try:
            min_free_gb = int(raw) if raw is not None else 50
        except (TypeError, ValueError):
            min_free_gb = 50
        if min_free_gb <= 0:
            return
        usage = shutil.disk_usage(self.settings.data_root)
        threshold = min_free_gb * 1024**3
        estimated = max(0, int(extra_bytes or 0))
        if usage.free < threshold or (estimated > 0 and usage.free - estimated < threshold):
            need_gb = (threshold + estimated) / 1024**3
            raise ApiError(
                507,
                "TSB_LOW_DISK_SPACE",
                f"数据卷剩余空间不足（需保留 {min_free_gb} GB，本次写入 {estimated / 1024**3:.2f} GB，"
                f"至少需剩余 {need_gb:.2f} GB）",
            )

    # —— 目录浏览 / 检查 ——

    def browse(self, raw_path: Any = None) -> dict[str, Any]:
        base = self._data_dir()
        if raw_path in (None, ""):
            resolved, relative = base, "data"
        else:
            resolved, relative = self._resolve_data_path(raw_path, allow_data_root=True)
        if resolved.is_file():
            raise ApiError(400, "TSB_LIBRARY_PATH_INVALID", "该路径是文件，无法浏览目录")
        entries: list[dict[str, Any]] = []
        try:
            children = sorted(resolved.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
        except OSError as cause:
            raise ApiError(400, "TSB_LIBRARY_PATH_INVALID", f"目录无法读取：{cause}") from cause
        library_root = self._library_dir().resolve()
        for child in children:
            name = child.name
            if _is_ignored_name(name) or name.startswith("."):
                continue
            if child.is_symlink():
                continue
            try:
                if resolved == library_root and child.is_dir() and name == "media":
                    continue
                is_dir = child.is_dir()
                if is_dir:
                    entry = {"name": name, "path": self._relative(child), "type": "dir"}
                else:
                    entry = {
                        "name": name,
                        "path": self._relative(child),
                        "type": "file",
                        "size": child.stat().st_size,
                    }
            except OSError:
                continue
            entries.append(entry)
        parent_rel: str | None = None
        if resolved != base and base in resolved.parents:
            candidate = resolved.parent
            if candidate == base or base in candidate.parents:
                parent_rel = self._relative(candidate)
        return {
            "path": relative,
            "name": resolved.name if resolved != base else "data",
            "parent": parent_rel,
            "entries": entries,
        }

    def _scan_source(self, resolved: Path) -> dict[str, Any]:
        data_dir = self._data_dir()
        library_dir = self._library_dir().resolve()
        if resolved == library_dir or library_dir in resolved.parents:
            # 不允许把上传缓存或媒体目录本身做成种子。
            rel_parts = resolved.relative_to(library_dir).parts if library_dir in resolved.parents else ()
            if not rel_parts or rel_parts[0] in (".uploads", "media"):
                raise ApiError(
                    400,
                    "TSB_LIBRARY_PATH_INVALID",
                    "不能选择 data/library 根目录、上传缓存或媒体目录作为游戏来源，请选择具体游戏目录",
                )
        if resolved.is_file():
            size = resolved.stat().st_size
            if size <= 0:
                raise ApiError(400, "TSB_LIBRARY_EMPTY", "文件为空，无法制作种子")
            return {
                "path": self._relative(resolved),
                "name": resolved.name,
                "kind": "file",
                "file_count": 1,
                "total_size": size,
                "size_text": format_size_text(size),
                "save_path": self._relative(resolved.parent),
                "preview": [resolved.name],
            }
        if not resolved.is_dir():
            raise ApiError(400, "TSB_LIBRARY_PATH_INVALID", "来源路径不存在")
        file_count = 0
        total_size = 0
        preview: list[str] = []
        for current, dirnames, filenames in os.walk(resolved, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "__MACOSX")
            current_path = Path(current)
            for filename in sorted(filenames):
                if _is_ignored_name(filename):
                    continue
                file_path = current_path / filename
                if file_path.is_symlink() or not file_path.is_file():
                    continue
                try:
                    size = file_path.stat().st_size
                except OSError:
                    continue
                file_count += 1
                total_size += size
                if len(preview) < 20:
                    preview.append(file_path.relative_to(resolved).as_posix())
                if file_count > 200000:
                    raise ApiError(400, "TSB_LIBRARY_TOO_MANY_FILES", "目录文件数量过多（超过 20 万），已中止扫描")
        if file_count == 0 or total_size <= 0:
            raise ApiError(
                400,
                "TSB_LIBRARY_EMPTY",
                "目录为空或没有有效数据文件（仅含空文件/系统文件）",
            )
        return {
            "path": self._relative(resolved),
            "name": resolved.name,
            "kind": "dir",
            "file_count": file_count,
            "total_size": total_size,
            "size_text": format_size_text(total_size),
            "save_path": self._relative(resolved.parent),
            "preview": preview,
        }

    def inspect_source(self, raw_path: Any) -> dict[str, Any]:
        resolved, _relative = self._resolve_data_path(raw_path)
        if not resolved.exists():
            raise ApiError(400, "TSB_LIBRARY_PATH_INVALID", f"路径不存在：{raw_path}")
        return self._scan_source(resolved)

    # —— 分片上传 ——

    @staticmethod
    def _validate_folder(raw: Any) -> str:
        if not isinstance(raw, str):
            raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", "folder 须为字符串")
        value = raw.strip()
        if not value or value in (".", "..") or "/" in value or "\\" in value:
            raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", "folder 须为单个合法的文件夹名")
        if any(ord(ch) < 32 for ch in value) or value.startswith("."):
            raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", "folder 含非法字符")
        if len(value.encode("utf-8")) > 120:
            raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", "folder 过长（最多 120 字节）")
        if _FOLDER_BAD_RE.search(value):
            raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", "folder 含非法字符")
        return value

    @staticmethod
    def _validate_rel_path(raw: Any) -> str:
        if not isinstance(raw, str) or not raw.strip():
            raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", "relative_path 须为非空字符串")
        text = raw.strip().replace("\\", "/")
        if text.startswith("/"):
            raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", "relative_path 须为相对路径")
        parts = [part for part in text.split("/") if part not in ("",)]
        if not parts:
            raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", "relative_path 非法")
        cleaned: list[str] = []
        for part in parts:
            if part in (".", "..") or part.startswith(".") or any(ord(ch) < 32 for ch in part):
                raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", f"路径片段非法：{part[:40]}")
            if len(part.encode("utf-8")) > 255:
                raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", "文件名过长（最多 255 字节）")
            cleaned.append(part)
        result = "/".join(cleaned)
        if len(result.encode("utf-8")) > 1000:
            raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", "relative_path 过长")
        return result

    def start_upload(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        total_raw = payload.get("total_size")
        if isinstance(total_raw, bool) or not isinstance(total_raw, int) or total_raw < 0:
            raise ApiError(400, "TSB_LIBRARY_UPLOAD_INVALID", "total_size 须为非负整数")
        filename_raw = payload.get("filename")
        rel_raw = payload.get("relative_path")
        folder_raw = payload.get("folder")
        if rel_raw in (None, ""):
            rel_raw = filename_raw
        rel_path = self._validate_rel_path(rel_raw)
        if folder_raw in (None, ""):
            # 未指定 folder 时：若 relative_path 带目录，以首段作为游戏文件夹；否则用文件名（去扩展名）。
            parts = rel_path.split("/")
            if len(parts) > 1:
                folder = self._validate_folder(parts[0])
                rel_path = "/".join(parts[1:])
            else:
                folder = sanitize_folder_name(Path(parts[0]).stem, "game")
        else:
            folder = self._validate_folder(folder_raw)
        filename = rel_path.split("/")[-1]
        self._ensure_disk_space(total_raw + 0)
        upload_id = uuid.uuid4().hex
        part_path = self._uploads_dir() / f"{upload_id}.part"
        try:
            part_path.write_bytes(b"")
        except OSError as cause:
            raise ApiError(500, "TSB_LIBRARY_UPLOAD_FAILED", f"创建上传临时文件失败：{cause}") from cause
        now = _now()
        conn = self._connect()
        try:
            self._cleanup_stale_uploads(conn)
            conn.execute(
                "INSERT INTO library_uploads (id, folder, rel_path, filename, total_size, received, "
                "status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 0, 'uploading', ?, ?)",
                (upload_id, folder, rel_path, filename, total_raw, now, now),
            )
        finally:
            conn.close()
        return {
            "upload_id": upload_id,
            "folder": folder,
            "relative_path": rel_path,
            "filename": filename,
            "total_size": total_raw,
            "received": 0,
            "offset": 0,
        }

    def _cleanup_stale_uploads(self, conn: sqlite3.Connection) -> None:
        cutoff = _now() - 7 * 24 * 3600
        rows = conn.execute(
            "SELECT id FROM library_uploads WHERE status = 'uploading' AND updated_at < ?",
            (cutoff,),
        ).fetchall()
        for row in rows:
            upload_id = str(row["id"])
            try:
                (self._uploads_dir() / f"{upload_id}.part").unlink(missing_ok=True)
            except OSError:
                pass
            conn.execute("UPDATE library_uploads SET status = 'canceled' WHERE id = ?", (upload_id,))

    def _upload_row(self, conn: sqlite3.Connection, upload_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM library_uploads WHERE id = ?", (upload_id,)).fetchone()
        if row is None:
            raise ApiError(404, "TSB_UPLOAD_NOT_FOUND", "上传会话不存在")
        return row

    def append_upload(self, upload_id: str, offset: int, data: bytes) -> dict[str, Any]:
        if len(data) > MAX_CHUNK_BYTES:
            raise ApiError(413, "TSB_UPLOAD_TOO_LARGE", f"单个分片不能超过 {MAX_CHUNK_BYTES // 1024 // 1024} MiB")
        with self._upload_lock:
            conn = self._connect()
            try:
                row = self._upload_row(conn, upload_id)
                if str(row["status"]) != "uploading":
                    raise ApiError(409, "TSB_UPLOAD_NOT_ACTIVE", "上传会话已结束")
                received = int(row["received"] or 0)
                total = int(row["total_size"] or 0)
                if offset != received:
                    raise ApiError(
                        409,
                        "TSB_UPLOAD_OFFSET",
                        f"上传偏移不一致（期望 {received}，收到 {offset}）",
                    )
                if received + len(data) > total:
                    raise ApiError(400, "TSB_UPLOAD_OVERFLOW", "写入长度超过声明的文件大小")
                if not data:
                    return {"upload_id": upload_id, "received": received, "total_size": total, "complete": received == total}
                part_path = self._uploads_dir() / f"{upload_id}.part"
                if not part_path.is_file() or part_path.stat().st_size != received:
                    raise ApiError(409, "TSB_UPLOAD_CORRUPT", "上传临时文件状态异常，请重新上传")
                try:
                    with part_path.open("ab") as handle:
                        handle.write(data)
                except OSError as cause:
                    raise ApiError(500, "TSB_LIBRARY_UPLOAD_FAILED", f"写入上传文件失败：{cause}") from cause
                new_received = received + len(data)
                conn.execute(
                    "UPDATE library_uploads SET received = ?, updated_at = ? WHERE id = ?",
                    (new_received, _now(), upload_id),
                )
                return {
                    "upload_id": upload_id,
                    "received": new_received,
                    "total_size": total,
                    "complete": new_received == total,
                }
            finally:
                conn.close()

    def complete_upload(self, upload_id: str) -> dict[str, Any]:
        with self._upload_lock:
            conn = self._connect()
            try:
                row = self._upload_row(conn, upload_id)
                if str(row["status"]) != "uploading":
                    raise ApiError(409, "TSB_UPLOAD_NOT_ACTIVE", "上传会话已结束")
                received = int(row["received"] or 0)
                total = int(row["total_size"] or 0)
                if received != total:
                    raise ApiError(
                        409,
                        "TSB_UPLOAD_INCOMPLETE",
                        f"文件尚未上传完成（{received}/{total} 字节）",
                    )
                folder = str(row["folder"])
                rel_path = str(row["rel_path"])
                target = self._ensure_inside_data(
                    self._library_dir() / folder / rel_path
                )
                part_path = self._uploads_dir() / f"{upload_id}.part"
                if not part_path.is_file():
                    raise ApiError(409, "TSB_UPLOAD_CORRUPT", "上传临时文件不存在，请重新上传")
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    part_path.replace(target)
                except OSError as cause:
                    raise ApiError(500, "TSB_LIBRARY_UPLOAD_FAILED", f"保存上传文件失败：{cause}") from cause
                conn.execute(
                    "UPDATE library_uploads SET status = 'done', updated_at = ? WHERE id = ?",
                    (_now(), upload_id),
                )
                game_path = self._relative(self._library_dir() / folder)
                return {
                    "upload_id": upload_id,
                    "folder": folder,
                    "relative_path": rel_path,
                    "path": self._relative(target),
                    "game_path": game_path,
                    "size": total,
                }
            finally:
                conn.close()

    def cancel_upload(self, upload_id: str) -> dict[str, Any]:
        with self._upload_lock:
            conn = self._connect()
            try:
                row = self._upload_row(conn, upload_id)
                try:
                    (self._uploads_dir() / f"{upload_id}.part").unlink(missing_ok=True)
                except OSError:
                    pass
                if str(row["status"]) == "uploading":
                    conn.execute(
                        "UPDATE library_uploads SET status = 'canceled', updated_at = ? WHERE id = ?",
                        (_now(), upload_id),
                    )
                return {"cancelled": True, "upload_id": upload_id}
            finally:
                conn.close()

    def list_uploads(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM library_uploads WHERE status = 'uploading' ORDER BY updated_at DESC LIMIT 100"
            ).fetchall()
        finally:
            conn.close()
        return {
            "items": [
                {
                    "upload_id": str(row["id"]),
                    "folder": row["folder"],
                    "relative_path": row["rel_path"],
                    "filename": row["filename"],
                    "total_size": int(row["total_size"] or 0),
                    "received": int(row["received"] or 0),
                    "created_at": int(row["created_at"] or 0),
                    "updated_at": int(row["updated_at"] or 0),
                }
                for row in rows
            ]
        }

    # —— 自建游戏 CRUD ——

    def _custom_game_row(self, conn: sqlite3.Connection, game_id: Any) -> sqlite3.Row:
        if isinstance(game_id, bool) or not isinstance(game_id, int):
            raise ApiError(400, "TSB_INVALID_REQUEST", "game_id 须为整数")
        row = conn.execute(
            "SELECT * FROM games WHERE id = ? AND is_custom = 1", (game_id,)
        ).fetchone()
        if row is None:
            raise ApiError(404, "TSB_CUSTOM_GAME_NOT_FOUND", "自建游戏不存在")
        return row

    def list_games(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            ids = [
                int(row["id"])
                for row in conn.execute(
                    "SELECT id FROM games WHERE is_custom = 1 ORDER BY updated_at DESC, id DESC"
                ).fetchall()
            ]
        finally:
            conn.close()
        items = [self.catalog.get_game(game_id) for game_id in ids]
        return {"items": items, "total": len(items)}

    def get_game(self, game_id: int) -> dict[str, Any]:
        conn = self._connect()
        try:
            self._custom_game_row(conn, game_id)
        finally:
            conn.close()
        return self.catalog.get_game(game_id)

    @staticmethod
    def _raw_from_row(row: sqlite3.Row) -> dict[str, Any]:
        try:
            raw = json.loads(row["raw_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            raw = {}
        return raw if isinstance(raw, dict) else {}

    def _current_fields(self, row: sqlite3.Row, raw: Mapping[str, Any]) -> dict[str, Any]:
        try:
            screenshots = json.loads(row["screenshots_json"] or "[]")
            if not isinstance(screenshots, list):
                screenshots = []
        except (TypeError, json.JSONDecodeError):
            screenshots = []
        try:
            titles = json.loads(row["titles_json"] or "[]")
            if not isinstance(titles, list):
                titles = []
        except (TypeError, json.JSONDecodeError):
            titles = []
        fields: dict[str, Any] = {
            "title": str(row["title"] or ""),
            "description": str(row["description"] or ""),
            "cover": str(row["cover"] or ""),
            "screenshots": [str(item) for item in screenshots if isinstance(item, str)],
            "titles": [str(item) for item in titles if isinstance(item, str)],
            "version": str(raw.get("version") or ""),
        }
        for key in ("developer", "publisher", "genre", "year", "image_format", "interface_lang", "voice_lang", "multiplayer"):
            fields[key] = str(row[key] or "")
        return fields

    def _validate_media_name(self, value: Any) -> str:
        if not isinstance(value, str) or not value.startswith(CUSTOM_MEDIA_PREFIX):
            raise ApiError(400, "TSB_LIBRARY_MEDIA_INVALID", "图片须为本站上传的自建媒体")
        name = value[len(CUSTOM_MEDIA_PREFIX) :]
        if not CUSTOM_MEDIA_NAME_RE.fullmatch(name):
            raise ApiError(400, "TSB_LIBRARY_MEDIA_INVALID", "图片地址非法")
        if not (self._media_dir() / name).is_file():
            raise ApiError(400, "TSB_LIBRARY_MEDIA_INVALID", "图片文件不存在")
        return value

    def _apply_payload_fields(
        self, fields: dict[str, Any], payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        if "title" in payload:
            title = payload.get("title")
            if not isinstance(title, str) or not title.strip():
                raise ApiError(400, "TSB_INVALID_REQUEST", "title 不能为空")
            title = title.strip()
            if len(title) > _TITLE_MAX:
                raise ApiError(400, "TSB_INVALID_REQUEST", f"title 过长（最多 {_TITLE_MAX} 字符）")
            fields["title"] = title
        for key, limit in _TEXT_FIELD_LIMITS.items():
            if key not in payload:
                continue
            value = payload.get(key)
            if value is None:
                value = ""
            if not isinstance(value, str):
                raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 须为字符串")
            value = value.strip()
            if len(value) > limit:
                raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 过长（最多 {limit} 字符）")
            fields[key] = value
        if "titles" in payload:
            raw_titles = payload.get("titles")
            titles: list[str] = []
            if isinstance(raw_titles, str):
                separators = re.split(r"[\n|]+", raw_titles)
                candidates = [part.strip() for part in separators]
            elif isinstance(raw_titles, list):
                candidates = [str(part).strip() for part in raw_titles if isinstance(part, (str, int, float))]
            else:
                raise ApiError(400, "TSB_INVALID_REQUEST", "titles 须为字符串数组或换行/竖线分隔的文本")
            for candidate in candidates:
                if not candidate or candidate == fields["title"] or candidate in titles:
                    continue
                if len(candidate) > 200:
                    raise ApiError(400, "TSB_INVALID_REQUEST", "别名过长（最多 200 字符）")
                titles.append(candidate)
            if len(titles) > _TITLES_MAX:
                raise ApiError(400, "TSB_INVALID_REQUEST", f"别名最多 {_TITLES_MAX} 个")
            fields["titles"] = titles
        if "cover" in payload:
            cover = payload.get("cover")
            if cover in (None, ""):
                fields["cover"] = ""
            else:
                fields["cover"] = self._validate_media_name(cover)
        if "screenshots" in payload:
            raw_shots = payload.get("screenshots")
            if not isinstance(raw_shots, list):
                raise ApiError(400, "TSB_INVALID_REQUEST", "screenshots 须为图片地址数组")
            shots: list[str] = []
            for item in raw_shots:
                url = self._validate_media_name(item)
                if url not in shots:
                    shots.append(url)
            if len(shots) > MAX_SCREENSHOTS:
                raise ApiError(400, "TSB_INVALID_REQUEST", f"截图最多 {MAX_SCREENSHOTS} 张")
            fields["screenshots"] = shots
        return fields

    def _compose_custom_record(
        self,
        exported_topic_id: str,
        fields: Mapping[str, Any],
        *,
        magnet: str,
        btih: str | None,
        size_text: str,
        size_bytes: int | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        raw: dict[str, Any] = {
            "topic_id": exported_topic_id,
            "title": fields["title"],
            "magnet": magnet,
            "size": size_text,
            "url": "",
            "year": fields.get("year", ""),
            "genre": fields.get("genre", ""),
            "developer": fields.get("developer", ""),
            "publisher": fields.get("publisher", ""),
            "image_format": fields.get("image_format", ""),
            "interface_lang": fields.get("interface_lang", ""),
            "voice_lang": fields.get("voice_lang", ""),
            "multiplayer": fields.get("multiplayer", ""),
            "cover": fields.get("cover", ""),
            "screenshots": list(fields.get("screenshots") or []),
            "description": fields.get("description", ""),
            "titles": list(fields.get("titles") or []),
            "version": fields.get("version", ""),
            "content_type": "game",
            "schema_version": 1,
        }
        cols = {
            "title": raw["title"],
            "title_clean": clean_title(raw["title"]),
            "size_text": size_text or None,
            "size_bytes": size_bytes,
            "magnet": magnet,
            "btih": btih,
            "url": "",
            "year": raw["year"],
            "genre": raw["genre"],
            "developer": raw["developer"],
            "publisher": raw["publisher"],
            "image_format": raw["image_format"],
            "interface_lang": raw["interface_lang"],
            "voice_lang": raw["voice_lang"],
            "multiplayer": raw["multiplayer"],
            "cover": raw["cover"],
            "screenshots_json": json.dumps(raw["screenshots"], ensure_ascii=False),
            "description": raw["description"],
            "titles_json": json.dumps(raw["titles"], ensure_ascii=False),
            "raw_json": json.dumps(raw, ensure_ascii=False, separators=(",", ":")),
        }
        return raw, cols

    def create_game(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ApiError(400, "TSB_INVALID_REQUEST", "游戏信息须为 JSON 对象")
        fields: dict[str, Any] = {
            "title": "",
            "description": "",
            "cover": "",
            "screenshots": [],
            "titles": [],
            "version": "",
        }
        for key in _TEXT_FIELD_LIMITS:
            fields[key] = ""
        # title 先校验再处理 titles（titles 会与 title 去重）
        if "titles" in payload:
            payload_titles = payload.get("titles")
        else:
            payload_titles = None
        ordered = dict(payload)
        if "title" not in ordered or not str(ordered.get("title") or "").strip():
            raise ApiError(400, "TSB_INVALID_REQUEST", "title 不能为空")
        if "titles" in ordered:
            ordered.pop("titles", None)
        fields = self._apply_payload_fields(fields, ordered)
        if payload_titles is not None:
            fields = self._apply_payload_fields(fields, {"titles": payload_titles})
        magnet = ""
        btih: str | None = None
        raw_magnet = payload.get("magnet")
        if raw_magnet not in (None, ""):
            if not isinstance(raw_magnet, str):
                raise ApiError(400, "TSB_INVALID_MAGNET", "magnet 须为字符串")
            magnet = raw_magnet.strip()
            btih = parse_btih(magnet)
            if btih is None:
                raise ApiError(400, "TSB_INVALID_MAGNET", "磁力链接非法或缺少 btih")
        now = _now()
        conn = self._connect()
        try:
            source_id = self.catalog._custom_source_id(conn)
            game_id = self.catalog.next_custom_game_id(conn)
            exported_topic_id = f"custom-{uuid.uuid4().hex[:10]}"
            default_lang = str(read_setting(conn, "catalog.default_lang") or "zh_hans")
            _raw, cols = self._compose_custom_record(
                exported_topic_id, fields, magnet=magnet, btih=btih, size_text="", size_bytes=None
            )
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT INTO games (id, topic_id, exported_topic_id, source_id, source_ids_json, "
                    "alt_topic_ids_json, title, title_clean, size_text, size_bytes, btih, magnet, url, year, "
                    "genre, developer, publisher, image_format, interface_lang, voice_lang, multiplayer, "
                    "cover, screenshots_json, description, titles_json, first_seen_at, updated_at, lang, "
                    "raw_json, is_custom) "
                    "VALUES (?, ?, ?, ?, '[]', '[]', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                    (
                        game_id, exported_topic_id, exported_topic_id, source_id,
                        cols["title"], cols["title_clean"], cols["size_text"], cols["size_bytes"],
                        cols["btih"], cols["magnet"], cols["url"], cols["year"], cols["genre"],
                        cols["developer"], cols["publisher"], cols["image_format"],
                        cols["interface_lang"], cols["voice_lang"], cols["multiplayer"],
                        cols["cover"], cols["screenshots_json"], cols["description"],
                        cols["titles_json"], now, now, default_lang, cols["raw_json"],
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        self.catalog.refresh_custom_catalog()
        return self.get_game(game_id)

    def update_game(self, game_id: int, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ApiError(400, "TSB_INVALID_REQUEST", "游戏信息须为 JSON 对象")
        conn = self._connect()
        try:
            row = self._custom_game_row(conn, game_id)
            raw = self._raw_from_row(row)
            fields = self._current_fields(row, raw)
            fields = self._apply_payload_fields(fields, payload)
            magnet = str(row["magnet"] or "")
            btih = row["btih"]
            if "magnet" in payload:
                raw_magnet = payload.get("magnet")
                if raw_magnet in (None, ""):
                    magnet, btih = "", None
                else:
                    if not isinstance(raw_magnet, str):
                        raise ApiError(400, "TSB_INVALID_MAGNET", "magnet 须为字符串")
                    magnet = raw_magnet.strip()
                    btih = parse_btih(magnet)
                    if btih is None:
                        raise ApiError(400, "TSB_INVALID_MAGNET", "磁力链接非法或缺少 btih")
            old_cover = str(row["cover"] or "")
            try:
                old_screenshots = json.loads(row["screenshots_json"] or "[]")
            except (TypeError, json.JSONDecodeError):
                old_screenshots = []
            exported_topic_id = str(row["exported_topic_id"])
            _raw, cols = self._compose_custom_record(
                exported_topic_id,
                fields,
                magnet=magnet,
                btih=str(btih) if btih else None,
                size_text=str(row["size_text"] or ""),
                size_bytes=int(row["size_bytes"]) if row["size_bytes"] is not None else None,
            )
            now = _now()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE games SET title = ?, title_clean = ?, size_text = ?, size_bytes = ?, "
                    "btih = ?, magnet = ?, year = ?, genre = ?, developer = ?, publisher = ?, "
                    "image_format = ?, interface_lang = ?, voice_lang = ?, multiplayer = ?, cover = ?, "
                    "screenshots_json = ?, description = ?, titles_json = ?, raw_json = ?, updated_at = ? "
                    "WHERE id = ? AND is_custom = 1",
                    (
                        cols["title"], cols["title_clean"], cols["size_text"], cols["size_bytes"],
                        cols["btih"], cols["magnet"], cols["year"], cols["genre"], cols["developer"],
                        cols["publisher"], cols["image_format"], cols["interface_lang"],
                        cols["voice_lang"], cols["multiplayer"], cols["cover"], cols["screenshots_json"],
                        cols["description"], cols["titles_json"], cols["raw_json"], now, game_id,
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        self.catalog.refresh_custom_catalog()
        removed = {old_cover, *old_screenshots} - set(fields.get("screenshots") or []) - {fields.get("cover")}
        if removed:
            self._cleanup_media_urls(removed)
        return self.get_game(game_id)

    def delete_game(self, game_id: int) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = self._custom_game_row(conn, game_id)
            try:
                screenshots = json.loads(row["screenshots_json"] or "[]")
            except (TypeError, json.JSONDecodeError):
                screenshots = []
            media_candidates = {str(row["cover"] or "")}
            if isinstance(screenshots, list):
                media_candidates.update(str(item) for item in screenshots if isinstance(item, str))
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM games_fts WHERE rowid = ?", (game_id,))
                conn.execute("DELETE FROM game_collections WHERE game_id = ?", (game_id,))
                conn.execute("DELETE FROM games WHERE id = ? AND is_custom = 1", (game_id,))
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        self.catalog.refresh_custom_catalog()
        self._cleanup_media_urls(media_candidates)
        return {"deleted": True, "id": game_id}

    # —— 封面 / 截图 ——

    def _cleanup_media_urls(self, urls: set[str]) -> None:
        names = [
            url[len(CUSTOM_MEDIA_PREFIX) :]
            for url in urls
            if isinstance(url, str) and url.startswith(CUSTOM_MEDIA_PREFIX)
        ]
        if not names:
            return
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT cover, screenshots_json FROM games WHERE is_custom = 1"
            ).fetchall()
        finally:
            conn.close()
        referenced: set[str] = set()
        for row in rows:
            if row["cover"]:
                referenced.add(str(row["cover"]))
            try:
                shots = json.loads(row["screenshots_json"] or "[]")
            except (TypeError, json.JSONDecodeError):
                shots = []
            if isinstance(shots, list):
                referenced.update(str(item) for item in shots if isinstance(item, str))
        for name in names:
            if CUSTOM_MEDIA_PREFIX + name in referenced:
                continue
            if not CUSTOM_MEDIA_NAME_RE.fullmatch(name):
                continue
            try:
                (self._media_dir() / name).unlink(missing_ok=True)
            except OSError:
                pass

    def add_game_image(
        self, game_id: int, kind: str, raw: bytes, *, filename: str = ""
    ) -> dict[str, Any]:
        if kind not in IMAGE_KINDS:
            raise ApiError(400, "TSB_INVALID_REQUEST", "kind 须为 cover 或 screenshot")
        if not raw:
            raise ApiError(400, "TSB_LIBRARY_MEDIA_INVALID", "图片内容为空")
        if len(raw) > MAX_CUSTOM_SIZE_BYTES:
            raise ApiError(413, "TSB_LIBRARY_MEDIA_TOO_LARGE", "图片体积超过上限（最大 12 MB）")
        conn = self._connect()
        try:
            row = self._custom_game_row(conn, game_id)
            current_cover = str(row["cover"] or "")
            try:
                screenshots = json.loads(row["screenshots_json"] or "[]")
                if not isinstance(screenshots, list):
                    screenshots = []
            except (TypeError, json.JSONDecodeError):
                screenshots = []
            if kind == "screenshot" and len(screenshots) >= MAX_SCREENSHOTS:
                raise ApiError(400, "TSB_LIBRARY_MEDIA_LIMIT", f"截图最多 {MAX_SCREENSHOTS} 张")
        finally:
            conn.close()
        try:
            processed, _width, _height = process_image(raw, IMAGE_KINDS[kind])
        except ValueError as cause:
            raise ApiError(400, "TSB_LIBRARY_MEDIA_INVALID", f"图片无法处理：{cause}") from cause
        name = f"{uuid.uuid4().hex}.webp"
        target = self._media_dir() / name
        tmp = target.with_suffix(".webp.tmp")
        try:
            tmp.write_bytes(processed)
            tmp.replace(target)
        except OSError as cause:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise ApiError(500, "TSB_LIBRARY_MEDIA_FAILED", f"保存图片失败：{cause}") from cause
        url = f"{CUSTOM_MEDIA_PREFIX}{name}"
        try:
            if kind == "cover":
                updated = self.update_game(game_id, {"cover": url})
                if current_cover and current_cover != url:
                    self._cleanup_media_urls({current_cover})
            else:
                updated = self.update_game(game_id, {"screenshots": [*screenshots, url]})
        except Exception:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        updated["uploaded_image"] = url
        return updated

    def remove_game_image(self, game_id: int, url: str, kind: str = "") -> dict[str, Any]:
        if not isinstance(url, str) or not url.startswith(CUSTOM_MEDIA_PREFIX):
            raise ApiError(400, "TSB_LIBRARY_MEDIA_INVALID", "图片地址非法")
        conn = self._connect()
        try:
            row = self._custom_game_row(conn, game_id)
            cover = str(row["cover"] or "")
            try:
                screenshots = json.loads(row["screenshots_json"] or "[]")
                if not isinstance(screenshots, list):
                    screenshots = []
            except (TypeError, json.JSONDecodeError):
                screenshots = []
        finally:
            conn.close()
        payload: dict[str, Any] = {}
        if kind == "cover" or (not kind and cover == url and url not in screenshots):
            if cover == url:
                payload["cover"] = ""
            elif kind == "cover":
                raise ApiError(404, "TSB_LIBRARY_MEDIA_NOT_FOUND", "封面不存在")
        else:
            remaining = [item for item in screenshots if item != url]
            if len(remaining) == len(screenshots):
                if cover == url:
                    payload["cover"] = ""
                else:
                    raise ApiError(404, "TSB_LIBRARY_MEDIA_NOT_FOUND", "截图不存在")
            else:
                payload["screenshots"] = remaining
        return self.update_game(game_id, payload)

    # —— 制种 / 做种任务 ——

    def _resolve_trackers(self) -> list[str]:
        conn = self._connect()
        try:
            raw = read_setting(conn, "bt.extra_trackers")
        finally:
            conn.close()
        if isinstance(raw, (list, tuple)):
            try:
                return normalize_tracker_list(raw)
            except Exception:
                pass
        return list(DEFAULT_PUBLIC_TRACKERS)

    def _update_job(self, job_id: str, **updates: Any) -> None:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.update(updates)
            job["updated_at"] = _now()

    def _prune_jobs_locked(self) -> None:
        if len(self._jobs) <= 40:
            return
        finished = sorted(
            (job for job in self._jobs.values() if job["status"] != "running"),
            key=lambda item: item["updated_at"],
        )
        for job in finished[: len(self._jobs) - 40]:
            self._jobs.pop(str(job["id"]), None)

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise ApiError(404, "TSB_LIBRARY_JOB_NOT_FOUND", "制种任务不存在或已过期")
            return json.loads(json.dumps(job, ensure_ascii=False))

    def start_publish(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        source_info = self.inspect_source(payload.get("path"))
        game_id_raw = payload.get("game_id")
        game_payload = payload.get("game")
        if game_payload is not None and not isinstance(game_payload, Mapping):
            raise ApiError(400, "TSB_INVALID_REQUEST", "game 须为 JSON 对象")
        if game_id_raw is not None:
            if isinstance(game_id_raw, bool) or not isinstance(game_id_raw, int):
                raise ApiError(400, "TSB_INVALID_REQUEST", "game_id 须为整数")
            self.get_game(game_id_raw)
            if game_payload:
                self.update_game(game_id_raw, game_payload)
            game_id = game_id_raw
        else:
            create_payload = dict(game_payload or {})
            if not str(create_payload.get("title") or "").strip():
                create_payload["title"] = source_info["name"] or "未命名游戏"
            game_id = int(self.create_game(create_payload)["id"])
        job_id = uuid.uuid4().hex
        now = _now()
        job = {
            "id": job_id,
            "kind": "publish",
            "status": "running",
            "stage": "准备制种",
            "progress": 0.0,
            "message": "",
            "error": None,
            "result": None,
            "game_id": game_id,
            "source_path": source_info["path"],
            "created_at": now,
            "updated_at": now,
        }
        with self._jobs_lock:
            self._jobs[job_id] = job
            self._prune_jobs_locked()
        thread = threading.Thread(
            target=self._run_publish_job,
            args=(job_id, source_info, game_id),
            name=f"tsb-library-{job_id[:6]}",
            daemon=True,
        )
        thread.start()
        return {
            "job_id": job_id,
            "game_id": game_id,
            "source": source_info,
            "game": self.get_game(game_id),
        }

    def _apply_torrent_to_game(self, game_id: int, built: BuiltTorrent) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = self._custom_game_row(conn, game_id)
            raw = self._raw_from_row(row)
            size_text = format_size_text(built.total_size)
            raw["magnet"] = built.magnet
            raw["size"] = size_text
            now = _now()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE games SET magnet = ?, btih = ?, size_text = ?, size_bytes = ?, "
                    "raw_json = ?, updated_at = ? WHERE id = ? AND is_custom = 1",
                    (
                        built.magnet,
                        built.info_hash,
                        size_text,
                        built.total_size,
                        json.dumps(raw, ensure_ascii=False, separators=(",", ":")),
                        now,
                        game_id,
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        self.catalog.refresh_custom_catalog()
        return self.get_game(game_id)

    def _run_publish_job(self, job_id: str, source_info: Mapping[str, Any], game_id: int) -> None:
        try:
            source = self._resolve_data_path(source_info["path"])[0]
            conn = self._connect()
            try:
                row = self._custom_game_row(conn, game_id)
                title = str(row["title"] or source_info["name"] or "未命名游戏")
                exported_topic_id = str(row["exported_topic_id"])
            finally:
                conn.close()
            trackers = self._resolve_trackers()

            def on_progress(value: float) -> None:
                self._update_job(
                    job_id,
                    progress=round(max(0.0, min(1.0, value)) * 100.0, 1),
                    stage=f"计算分片哈希 {int(max(0.0, min(1.0, value)) * 100)}%",
                )

            built = build_torrent(
                source,
                trackers=trackers,
                comment=f"TorrentSeedBox: {title}",
                progress=on_progress,
            )
            self._update_job(job_id, progress=100.0, stage="写入种子文件并开始做种")
            torrent_path = self._torrent_dir() / f"{built.info_hash}.torrent"
            tmp_path = torrent_path.with_suffix(".torrent.tmp")
            tmp_path.write_bytes(built.torrent_bytes)
            tmp_path.replace(torrent_path)
            save_rel = self._relative(source.parent)
            task_view, duplicate = self.tasks.create_library_seed_task(
                btih=built.info_hash,
                magnet=built.magnet,
                title=title,
                save_path=save_rel,
                root_name=built.name,
                topic_id=exported_topic_id,
            )
            self._update_job(job_id, stage="更新游戏目录")
            game = self._apply_torrent_to_game(game_id, built)
            publish_summary = None
            if self.publish is not None:
                try:
                    publish_summary = self.publish.maybe_auto_publish()
                except Exception:  # noqa: BLE001 - 自动发布失败不影响做种与目录写入
                    logger.exception("auto publish after library publish failed")
            size_text = format_size_text(built.total_size)
            result = {
                "game_id": game_id,
                "game": game,
                "task": task_view,
                "duplicate_task": duplicate,
                "info_hash": built.info_hash,
                "btih": built.info_hash,
                "magnet": built.magnet,
                "torrent_url": f"/t/{built.info_hash}.torrent",
                "name": built.name,
                "size_text": size_text,
                "size_bytes": built.total_size,
                "file_count": built.file_count,
                "piece_length": built.piece_length,
                "piece_count": built.piece_count,
                "source_path": source_info["path"],
                "publish": publish_summary,
            }
            self._update_job(
                job_id,
                status="done",
                stage="完成",
                progress=100.0,
                message="制种完成，已开始做种并写入游戏目录",
                result=result,
            )
        except TorrentBuildCancelled as exc:
            self._update_job(job_id, status="error", stage="已取消", error=str(exc))
        except TorrentBuildError as exc:
            self._update_job(job_id, status="error", stage="失败", error=f"制种失败：{exc}")
        except ApiError as exc:
            self._update_job(job_id, status="error", stage="失败", error=exc.message)
        except Exception as exc:  # noqa: BLE001 - 后台任务兜底
            logger.exception("library publish job %s failed", job_id)
            self._update_job(job_id, status="error", stage="失败", error=f"制种失败：{exc}")

    # —— 公开产物 ——

    def torrent_file_path(self, btih: str) -> Path | None:
        token = str(btih or "").strip().lower()
        if token.endswith(".torrent"):
            token = token[: -len(".torrent")]
        if not BTIH_RE.fullmatch(token):
            return None
        path = self._torrent_dir() / f"{token}.torrent"
        return path if path.is_file() else None

    def read_custom_media(self, filename: str) -> bytes | None:
        if not CUSTOM_MEDIA_NAME_RE.fullmatch(str(filename or "")):
            return None
        path = self._media_dir() / filename
        if not path.is_file():
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None