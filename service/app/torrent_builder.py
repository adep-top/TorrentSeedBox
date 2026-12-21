"""自建游戏制种：纯 Python BEP-3 torrent 生成（bencode、分片 SHA-1、infohash、magnet）。

不依赖 libtorrent，便于单测与无 libtorrent 环境；生成的 .torrent 由 libtorrent 2.x 直接加载做种
（已验证 `lt.torrent_info(path)` 的 info_hash 与这里计算的 SHA-1 一致）。
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

MIN_PIECE_SIZE = 16 * 1024
MAX_PIECE_SIZE = 8 * 1024 * 1024
TARGET_PIECES = 2048
READ_CHUNK = 1024 * 1024
CREATED_BY = "TorrentSeedBox"

# 常见系统垃圾文件，不写入种子（避免不同平台自动生成文件导致校验失败）。
IGNORED_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
IGNORED_PREFIXES = ("._", ".tsb-")


class TorrentBuildError(ValueError):
    """制种输入非法（路径越界/为空/无法读取等）。"""


class TorrentBuildCancelled(TorrentBuildError):
    """制种被调用方取消。"""


@dataclass(frozen=True)
class TorrentFileEntry:
    path: str
    size: int


@dataclass(frozen=True)
class BuiltTorrent:
    torrent_bytes: bytes
    info_hash: str
    magnet: str
    name: str
    total_size: int
    piece_length: int
    piece_count: int
    files: list[TorrentFileEntry] = field(default_factory=list)

    @property
    def file_count(self) -> int:
        return len(self.files)


def bencode(value: Any) -> bytes:
    """BEP-3 编码：dict 按键的字节序排序，保证 info 字典规范可复现。"""
    if isinstance(value, bool):
        raise TorrentBuildError("bencode 不支持 bool")
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return b"%d:%s" % (len(raw), raw)
    if isinstance(value, (list, tuple)):
        return b"l" + b"".join(bencode(item) for item in value) + b"e"
    if isinstance(value, dict):
        items: list[tuple[bytes, Any]] = []
        for key, item in value.items():
            key_bytes = key.encode("utf-8") if isinstance(key, str) else bytes(key)
            items.append((key_bytes, item))
        items.sort(key=lambda pair: pair[0])
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in items) + b"e"
    raise TorrentBuildError(f"bencode 不支持的类型：{type(value).__name__}")


def bdecode(data: bytes) -> Any:
    """BEP-3 解码（仅用于验证/测试）。"""
    value, offset = _bdecode_at(data, 0)
    if offset != len(data):
        raise TorrentBuildError("bencode 尾部存在多余数据")
    return value


def _bdecode_at(data: bytes, offset: int) -> tuple[Any, int]:
    if offset >= len(data):
        raise TorrentBuildError("bencode 数据截断")
    marker = data[offset : offset + 1]
    if marker == b"i":
        end = data.index(b"e", offset)
        return int(data[offset + 1 : end]), end + 1
    if marker == b"l":
        offset += 1
        items: list[Any] = []
        while data[offset : offset + 1] != b"e":
            item, offset = _bdecode_at(data, offset)
            items.append(item)
        return items, offset + 1
    if marker == b"d":
        offset += 1
        result: dict[bytes, Any] = {}
        while data[offset : offset + 1] != b"e":
            key, offset = _bdecode_at(data, offset)
            if not isinstance(key, bytes):
                raise TorrentBuildError("bencode 字典键须为字节串")
            item, offset = _bdecode_at(data, offset)
            result[key] = item
        return result, offset + 1
    if marker.isdigit():
        colon = data.index(b":", offset)
        length = int(data[offset:colon])
        start = colon + 1
        end = start + length
        if end > len(data):
            raise TorrentBuildError("bencode 字节串截断")
        return data[start:end], end
    raise TorrentBuildError("bencode 非法标记")


def choose_piece_size(total_size: int) -> int:
    """按总大小选择 2 的幂分片：16 KiB 起，控制分片数在 ~2048 以内，最大 8 MiB。"""
    size = MIN_PIECE_SIZE
    while size < MAX_PIECE_SIZE and total_size / size > TARGET_PIECES:
        size *= 2
    return size


def _is_ignored(name: str) -> bool:
    return name in IGNORED_NAMES or name.startswith(IGNORED_PREFIXES)


def _collect_files(source: Path) -> tuple[str, list[tuple[str, Path, int]]]:
    """返回 (根名称, [(相对路径, 绝对路径, 大小)])；目录按相对路径排序。"""
    if source.is_symlink():
        raise TorrentBuildError("不支持符号链接路径")
    if source.is_file():
        size = source.stat().st_size
        return source.name, [(source.name, source, size)]
    if not source.is_dir():
        raise TorrentBuildError(f"路径不存在或不是文件/目录：{source.name}")
    entries: list[tuple[str, Path, int]] = []
    for current, dirnames, filenames in os.walk(source, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "__MACOSX")
        current_path = Path(current)
        for filename in sorted(filenames):
            if _is_ignored(filename):
                continue
            file_path = current_path / filename
            if file_path.is_symlink() or not file_path.is_file():
                continue
            relative = file_path.relative_to(source).as_posix()
            entries.append((relative, file_path, file_path.stat().st_size))
    entries.sort(key=lambda item: item[0])
    return source.name, entries


def _iter_hash(
    entries: Iterable[tuple[str, Path, int]],
    piece_length: int,
    *,
    progress: Callable[[int, int], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> tuple[bytes, int]:
    """按 BEP-3 顺序流式计算 pieces，返回 (pieces 字节串, 已读总字节)。"""
    pieces = bytearray()
    buffer = bytearray()
    offset = 0
    hashed_bytes = 0

    def flush_full_pieces() -> None:
        nonlocal offset
        while len(buffer) - offset >= piece_length:
            pieces.extend(hashlib.sha1(buffer[offset : offset + piece_length]).digest())
            offset += piece_length
        if offset > 4 * piece_length:
            del buffer[:offset]
            offset = 0

    for _relative, file_path, _size in entries:
        try:
            handle = file_path.open("rb")
        except OSError as cause:
            raise TorrentBuildError(f"无法读取文件：{file_path.name}（{cause}）") from cause
        with handle:
            while True:
                if cancel is not None and cancel():
                    raise TorrentBuildCancelled("制种已取消")
                chunk = handle.read(READ_CHUNK)
                if not chunk:
                    break
                buffer.extend(chunk)
                hashed_bytes += len(chunk)
                flush_full_pieces()
                if progress is not None:
                    progress(hashed_bytes, 0)
    if buffer[offset:]:
        pieces.extend(hashlib.sha1(bytes(buffer[offset:])).digest())
    if not pieces:
        raise TorrentBuildError("没有可写入种子的有效数据（文件均为空）")
    return bytes(pieces), hashed_bytes


def build_magnet(
    info_hash: str,
    *,
    name: str = "",
    trackers: Iterable[str] = (),
    web_seeds: Iterable[str] = (),
) -> str:
    parts = [f"xt=urn:btih:{info_hash.lower()}"]
    if name:
        parts.append(f"dn={quote(name, safe='')}")
    seen: set[str] = set()
    for tracker in trackers:
        cleaned = str(tracker or "").strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        parts.append(f"tr={quote(cleaned, safe='')}")
    for seed in web_seeds:
        cleaned = str(seed or "").strip()
        if cleaned:
            parts.append(f"ws={quote(cleaned, safe='')}")
    return "magnet:?" + "&".join(parts)


def build_torrent(
    source: Path,
    *,
    name: str | None = None,
    trackers: Iterable[str] = (),
    comment: str = "",
    private: bool = False,
    progress: Callable[[float], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> BuiltTorrent:
    """从本地文件或目录生成 .torrent（目录为多文件种子，根名默认为目录名）。"""
    source = Path(source)
    root_name, entries = _collect_files(source)
    if name is not None and str(name).strip():
        root_name = str(name).strip()
    candidate_names = [root_name]
    if source.is_dir():
        candidate_names.extend(rel for rel, _path, _size in entries)
    for value in candidate_names:
        limit = 255 if value == root_name else 1024
        if len(value.encode("utf-8")) > limit:
            raise TorrentBuildError("文件名过长，无法生成种子")
    total_size = sum(size for _rel, _path, size in entries)
    if not entries or total_size <= 0:
        raise TorrentBuildError("目录为空或没有有效数据文件")
    piece_length = choose_piece_size(total_size)
    tracker_list = [str(item).strip() for item in trackers if str(item or "").strip()]

    def on_progress(done: int, _total: int) -> None:
        if progress is not None:
            progress(min(1.0, done / total_size))

    pieces, hashed = _iter_hash(
        entries, piece_length, progress=on_progress if progress is not None else None, cancel=cancel
    )
    if hashed != total_size:
        raise TorrentBuildError("文件在制种过程中发生变化，请重试")
    if source.is_dir():
        info: dict[str, Any] = {
            "name": root_name,
            "piece length": piece_length,
            "pieces": pieces,
            "files": [
                {"length": size, "path": rel.split("/")} for rel, _path, size in entries
            ],
        }
    else:
        info = {
            "name": root_name,
            "piece length": piece_length,
            "pieces": pieces,
            "length": total_size,
        }
    if private:
        info["private"] = 1
    raw_info = bencode(info)
    info_hash = hashlib.sha1(raw_info).hexdigest()
    torrent: dict[str, Any] = {
        "info": info,
        "creation date": int(time.time()),
        "created by": CREATED_BY,
    }
    if tracker_list:
        torrent["announce"] = tracker_list[0]
        torrent["announce-list"] = [[tracker] for tracker in tracker_list]
    if comment:
        torrent["comment"] = comment
    torrent_bytes = bencode(torrent)
    magnet = build_magnet(info_hash, name=root_name, trackers=tracker_list)
    return BuiltTorrent(
        torrent_bytes=torrent_bytes,
        info_hash=info_hash,
        magnet=magnet,
        name=root_name,
        total_size=total_size,
        piece_length=piece_length,
        piece_count=len(pieces) // 20,
        files=[
            TorrentFileEntry(path=rel, size=size) for rel, _path, size in entries
        ],
    )


def format_size_text(total_bytes: int) -> str:
    """把字节数格式化为上游目录口径的大小文本（如 `1.25 GB`，1024 进制）。"""
    amount = float(max(0, int(total_bytes)))
    units = ["B", "KB", "MB", "GB", "TB"]
    unit = units[0]
    for candidate in units:
        unit = candidate
        if amount < 1024 or candidate == units[-1]:
            break
        amount /= 1024
    if unit == "B":
        return f"{int(amount)} B"
    return f"{amount:.2f} {unit}"