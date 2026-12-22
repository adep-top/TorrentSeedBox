"""下载 / 做种引擎（M1：S4 最小）：libtorrent 适配层、测试用 Fake 与未安装兜底。

- `LibtorrentEngine`：真实 libtorrent 2.x 会话，magnet 添加、暂停/恢复/重校验、
  状态快照、fastresume 导出与恢复、单任务限速；所有句柄以 40 位小写 hex btih 为键。
- `FakeTorrentEngine`：单测/本地无 libtorrent 时使用（显式注入 `create_app(settings, engine=...)`）。
- `UnavailableEngine`：本地未安装 libtorrent 且未注入引擎时的兜底（不阻断 S1 既有路由，
  添加任务时返回明确 `EngineError`）。

`create_engine(settings)` 在应用生命周期内使用；libtorrent 只在真实实现构造时延迟导入。
"""

from __future__ import annotations

import copy
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .config import Settings
from .db import connect, read_setting
from .trackers import (
    DEFAULT_PUBLIC_TRACKERS,
    append_trackers_to_magnet,
    magnet_tracker_urls,
    normalize_tracker_list,
    tracker_key,
)


class EngineError(RuntimeError):
    """引擎操作失败（未安装 libtorrent、会话/句柄异常等）。"""


# 对外友好文案：引擎未就绪时不向终端用户暴露 Python 模块名 / 异常类型 / 堆栈，
# 原始原因保留在异常的 __cause__ 与服务端日志中。
ENGINE_UNAVAILABLE_MSG = "下载引擎未就绪（libtorrent 不可用），请检查服务端部署"


@dataclass(frozen=True)
class TorrentFile:
    path: str
    size: int


@dataclass
class TorrentSnapshot:
    btih: str
    state: str = "queued"
    name: str = ""
    has_metadata: bool = False
    progress: float = 0.0
    total_size: int = 0
    downloaded_bytes: int = 0
    uploaded_bytes: int = 0
    ratio: float = 0.0
    dl_rate: int = 0
    ul_rate: int = 0
    num_peers: int = 0
    num_seeds: int = 0
    error: str | None = None
    files: list[TorrentFile] = field(default_factory=list)


class TorrentEngine(Protocol):
    ready: bool

    def add(
        self,
        btih: str,
        magnet: str,
        save_path: Path,
        *,
        paused: bool = False,
        download_limit: int = 0,
        upload_limit: int = 0,
        restore_fastresume: bool = True,
        seed_mode: bool = False,
        torrent_file: Path | None = None,
    ) -> None: ...

    def status(self, btih: str) -> TorrentSnapshot | None: ...
    def files(self, btih: str) -> list[TorrentFile]: ...
    def select_files(self, btih: str, selector: str) -> int: ...
    def set_sequential_download(self, btih: str, enabled: bool) -> None: ...
    def prefix_info(self, btih: str) -> dict[str, object] | None: ...
    def pause(self, btih: str) -> None: ...
    def resume(self, btih: str) -> None: ...
    def recheck(self, btih: str) -> None: ...
    def remove(self, btih: str) -> None: ...
    def set_limits(self, btih: str, download_limit: int, upload_limit: int) -> None: ...
    def set_global_limits(self, download_limit: int, upload_limit: int) -> None: ...
    def save_fastresume(self, btih: str) -> bool: ...
    def close(self) -> None: ...


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


# DHT 补发（force_dht_announce）节奏：libtorrent 2.x 中，若 torrent 在会话创建瞬间（DHT 尚未启动）添加，
# 或在磁力 tracker 不可达时首次 DHT 查找失败，下一次自动 DHT announce 会被推迟到 dht_announce_interval
# （默认 15 分钟）甚至更久，表现为「获取元数据」进度长时间不动。由后台线程按下面的节奏主动补发。
_KICK_FIRST_DELAY = 2.5      # 首次补发延迟（等会话的 DHT 启动完成，过早调用会被忽略）
_KICK_METADATA_INTERVAL = 15.0  # 尚未拿到元数据时的补发间隔
_KICK_STALLED_INTERVAL = 30.0   # 已拿元数据但无 peer 且未完成时的补发间隔
_KICK_RESUME_DELAY = 0.5        # 从暂停/下载队列恢复后的首次补发延迟

_DHT_BOOTSTRAP_NODES = ",".join(
    [
        "router.bittorrent.com:6881",
        "router.utorrent.com:6881",
        "dht.transmissionbt.com:6881",
        "dht.libtorrent.org:25401",
    ]
)


class LibtorrentEngine:
    """libtorrent 2.x 真实引擎（延迟导入；容器内由 requirements 安装 libtorrent==2.1.3）。"""

    ready = True
    supports_streaming = True

    def __init__(self, settings: Settings) -> None:
        try:
            import libtorrent as lt  # type: ignore[import-not-found]
        except Exception as cause:  # pragma: no cover - 依赖容器环境
            raise EngineError(ENGINE_UNAVAILABLE_MSG) from cause
        self._lt = lt
        self._settings = settings
        self._lock = threading.RLock()
        self._handles: dict[str, Any] = {}
        self._state_dir = settings.state_dir
        self._kick_state: dict[str, float] = {}
        self._magnets: dict[str, str] = {}
        self._tracker_added: dict[str, set[str]] = {}
        self._extra_trackers, self._auto_public_trackers, self._dht_enabled = (
            self._load_tracker_config()
        )
        self._stop_event = threading.Event()
        self._session = self._create_session()
        self._kicker = threading.Thread(
            target=self._announce_loop, name="tsb-dht-kicker", daemon=True
        )
        self._kicker.start()

    def _create_session(self) -> Any:
        conn = connect(self._settings.db_path)
        try:
            port = read_setting(conn, "bt.listen_port") or 6881
            dht = bool(read_setting(conn, "bt.dht"))
            lsd = bool(read_setting(conn, "bt.lsd"))
            upnp = bool(read_setting(conn, "bt.upnp"))
            dl_limit = int(read_setting(conn, "bt.global_download_limit") or 0)
            ul_limit = int(read_setting(conn, "bt.global_upload_limit") or 0)
        finally:
            conn.close()
        lt = self._lt
        pack: dict[str, Any] = {
            "listen_interfaces": f"0.0.0.0:{int(port)},[::]:{int(port)}",
            "enable_dht": dht,
            "enable_lsd": lsd,
            "enable_upnp": upnp,
            "enable_natpmp": upnp,
            "dht_bootstrap_nodes": _DHT_BOOTSTRAP_NODES,
            "download_rate_limit": max(0, dl_limit),
            "upload_rate_limit": max(0, ul_limit),
            "alert_mask": 0,
        }
        try:
            return lt.session(pack)
        except TypeError:  # pragma: no cover - 旧 binding 形态
            session = lt.session()
            session.apply_settings(pack)
            return session

    def _fastresume_path(self, btih: str) -> Path:
        return self._state_dir / f"{btih}.fastresume"

    def _apply_limits(self, handle: Any, download_limit: int, upload_limit: int) -> None:
        for name, value in (
            ("set_download_limit", download_limit),
            ("set_upload_limit", upload_limit),
        ):
            method = getattr(handle, name, None)
            if callable(method):
                try:
                    method(max(0, int(value)))
                except Exception:
                    pass

    def _load_tracker_config(self) -> tuple[list[str], bool, bool]:
        """读取 bt.extra_trackers / bt.auto_public_trackers / bt.dht；缺省或异常回退默认。"""
        extra = list(DEFAULT_PUBLIC_TRACKERS)
        auto = True
        dht = True
        try:
            conn = connect(self._settings.db_path)
            try:
                raw_extra = read_setting(conn, "bt.extra_trackers")
                raw_auto = read_setting(conn, "bt.auto_public_trackers")
                raw_dht = read_setting(conn, "bt.dht")
            finally:
                conn.close()
            if isinstance(raw_extra, (list, tuple)):
                try:
                    extra = normalize_tracker_list(raw_extra)
                except Exception:
                    extra = list(DEFAULT_PUBLIC_TRACKERS)
            if isinstance(raw_auto, bool):
                auto = raw_auto
            if isinstance(raw_dht, bool):
                dht = raw_dht
        except Exception:
            pass
        return extra, auto, dht

    def _resolve_extra_trackers(self, magnet: str) -> list[str]:
        """按设置决定本次追加的公共 tracker：auto=True 始终追加；否则仅在无 tr= 或 DHT 关闭时追加。"""
        extra = list(getattr(self, "_extra_trackers", None) or [])
        if not extra:
            return []
        if bool(getattr(self, "_auto_public_trackers", True)):
            return extra
        dht = bool(getattr(self, "_dht_enabled", True))
        if not dht or not magnet_tracker_urls(magnet):
            return extra
        return []

    @staticmethod
    def _apply_trackers_to_params(params: Any, trackers: list[str]) -> bool:
        """把 trackers 合并进 add_torrent_params（去重、tier=1）；返回是否已全部就位。"""
        if not trackers:
            return True
        raw_existing = getattr(params, "trackers", None)
        try:
            existing = [str(item) for item in raw_existing] if raw_existing is not None else []
        except Exception:
            existing = []
        seen = {tracker_key(url) for url in existing}
        to_add = [url for url in trackers if tracker_key(url) not in seen]
        if not to_add:
            return True
        merged = existing + to_add
        try:
            params.trackers = merged
        except Exception:
            return False
        tiers = getattr(params, "tracker_tiers", None)
        if tiers is not None:
            try:
                tier_list = [int(item) for item in tiers]
                if len(tier_list) < len(existing):
                    tier_list.extend([0] * (len(existing) - len(tier_list)))
                else:
                    tier_list = tier_list[: len(existing)]
                tier_list.extend([1] * len(to_add))
                params.tracker_tiers = tier_list
            except Exception:
                pass
        return True

    def _ensure_handle_trackers(self, handle: Any, btih: str) -> bool:
        """对已存在的句柄补加尚未加入的公共 tracker（每个 tracker 只加一次，并强制首播一次）。"""
        magnets = getattr(self, "_magnets", None)
        added_map = getattr(self, "_tracker_added", None)
        if magnets is None or added_map is None:
            return False
        magnet = magnets.get(btih)
        if magnet is None:
            return False
        wanted = self._resolve_extra_trackers(magnet)
        if not wanted:
            return False
        added = added_map.setdefault(btih, set())
        missing = [url for url in wanted if tracker_key(url) not in added]
        if not missing:
            return False
        method = getattr(handle, "add_tracker", None)
        if not callable(method):
            return False
        changed = False
        for url in missing:
            try:
                try:
                    method(url, 1)
                except TypeError:
                    method(url)
                added.add(tracker_key(url))
                changed = True
            except Exception:
                continue
        if changed:
            reannounce = getattr(handle, "force_reannounce", None)
            if callable(reannounce):
                try:
                    reannounce(60)
                except TypeError:
                    try:
                        reannounce()
                    except Exception:
                        pass
                except Exception:
                    pass
        return changed

    def set_extra_trackers(self, extra_trackers: list[str], auto_public_trackers: bool) -> int:
        """热更新公共 tracker 设置：更新内存配置并对现有句柄补加（返回补加的句柄数）。"""
        try:
            normalized = normalize_tracker_list(extra_trackers)
        except Exception as cause:
            raise EngineError(f"tracker 列表非法：{cause}") from cause
        self._extra_trackers = normalized
        self._auto_public_trackers = bool(auto_public_trackers)
        changed = 0
        with self._lock:
            items = list(self._handles.items())
        for btih, handle in items:
            try:
                if self._ensure_handle_trackers(handle, btih):
                    changed += 1
            except Exception:
                continue
        return changed

    def add(
        self,
        btih: str,
        magnet: str,
        save_path: Path,
        *,
        paused: bool = False,
        download_limit: int = 0,
        upload_limit: int = 0,
        restore_fastresume: bool = True,
        seed_mode: bool = False,
        torrent_file: Path | None = None,
    ) -> None:
        with self._lock:
            if btih in self._handles:
                return
            lt = self._lt
            save_path.mkdir(parents=True, exist_ok=True)
            params: Any | None = None
            resume_path = self._fastresume_path(btih)
            if restore_fastresume and resume_path.is_file():
                try:
                    reader = getattr(lt, "read_resume_data", None)
                    if callable(reader):
                        params = reader(resume_path.read_bytes())
                except Exception:
                    params = None
            params_from_magnet = False
            if params is None and torrent_file is not None and Path(torrent_file).is_file():
                # 本站自建种子：加载 .torrent 元数据，seed_mode 下无需 DHT 获取元数据即可直接做种。
                try:
                    loader = getattr(lt, "load_torrent_file", None)
                    if callable(loader):
                        params = loader(str(torrent_file))
                    else:
                        params = lt.add_torrent_params()
                        params.ti = lt.torrent_info(str(torrent_file))
                except Exception as cause:
                    raise EngineError(f"加载种子文件失败：{cause}") from cause
            if params is None:
                try:
                    params = lt.parse_magnet_uri(magnet)
                except Exception as cause:
                    raise EngineError(f"解析磁力失败：{cause}") from cause
                params_from_magnet = True
            resolved_trackers = self._resolve_extra_trackers(magnet)
            trackers_ready = self._apply_trackers_to_params(params, resolved_trackers)
            if not trackers_ready and params_from_magnet and resolved_trackers:
                # 绑定不支持直接赋值 trackers 时的降级：把 tr= 追加到 magnet 后重新解析。
                augmented = append_trackers_to_magnet(magnet, resolved_trackers)
                if augmented != magnet:
                    try:
                        params = lt.parse_magnet_uri(augmented)
                        trackers_ready = True
                    except Exception:
                        pass
            try:
                params.save_path = str(save_path)
            except Exception as cause:
                raise EngineError(f"设置保存路径失败：{cause}") from cause
            if seed_mode:
                # seed_mode：跳过已有数据哈希校验，直接按完整数据做种（导入已有数据快速做种）。
                seed_flag = getattr(getattr(lt, "torrent_flags", None), "seed_mode", None)
                if seed_flag is None:
                    raise EngineError("当前 libtorrent 不支持 seed_mode")
                try:
                    params.flags = int(getattr(params, "flags", 0) or 0) | int(seed_flag)
                except Exception as cause:
                    raise EngineError(f"设置 seed_mode 失败：{cause}") from cause
            try:
                handle = self._session.add_torrent(params)
            except Exception as cause:
                raise EngineError(f"添加任务失败：{cause}") from cause
            if paused:
                try:
                    handle.pause()
                except Exception:
                    pass
            else:
                # fastresume 可能带有历史 paused 标志：非暂停恢复时清除。
                try:
                    unset = getattr(handle, "unset_flags", None)
                    paused_flag = getattr(getattr(lt, "torrent_flags", None), "paused", None)
                    if callable(unset) and paused_flag is not None:
                        unset(paused_flag)
                except Exception:
                    pass
            self._apply_limits(handle, download_limit, upload_limit)
            self._handles[btih] = handle
            magnets = getattr(self, "_magnets", None)
            if magnets is not None:
                magnets[btih] = magnet
            tracker_added = getattr(self, "_tracker_added", None)
            if tracker_added is not None:
                tracker_added[btih] = (
                    {tracker_key(url) for url in resolved_trackers} if trackers_ready else set()
                )
            kick_state = getattr(self, "_kick_state", None)
            if kick_state is not None:
                kick_state[btih] = time.monotonic() + _KICK_FIRST_DELAY

    def _force_dht_announce(self, handle: Any) -> None:
        method = getattr(handle, "force_dht_announce", None)
        if callable(method):
            try:
                method()
            except Exception:
                pass

    def _kick_announces(self, now: float | None = None) -> int:
        """对仍缺元数据 / 已停滞无 peer 的未暂停任务补发一次 DHT announce；返回补发次数。"""
        current = time.monotonic() if now is None else now
        kicked = 0
        with self._lock:
            items = list(self._handles.items())
        for btih, handle in items:
            due = self._kick_state.get(btih)
            if due is None or current < due:
                continue
            try:
                status = handle.status()
            except Exception:
                self._kick_state[btih] = current + _KICK_METADATA_INTERVAL
                continue
            if bool(getattr(status, "paused", False)) or bool(getattr(status, "is_seeding", False)):
                self._kick_state[btih] = current + _KICK_STALLED_INTERVAL
                continue
            has_metadata = bool(getattr(status, "has_metadata", False))
            if has_metadata:
                try:
                    progress = float(getattr(status, "progress", 0.0) or 0.0)
                    peers = int(getattr(status, "num_peers", 0) or 0)
                except (TypeError, ValueError):
                    progress, peers = 0.0, 0
                if progress >= 1.0 or peers > 0:
                    self._kick_state[btih] = current + _KICK_STALLED_INTERVAL
                    continue
                interval = _KICK_STALLED_INTERVAL
            else:
                interval = _KICK_METADATA_INTERVAL
            try:
                self._ensure_handle_trackers(handle, btih)
            except Exception:
                pass
            self._force_dht_announce(handle)
            self._kick_state[btih] = current + interval
            kicked += 1
        return kicked

    def _announce_loop(self) -> None:
        while not self._stop_event.wait(1.0):
            try:
                self._kick_announces()
            except Exception:
                pass

    def _files_locked(self, handle: Any) -> list[TorrentFile]:
        try:
            info = handle.torrent_file()
        except Exception:
            info = None
        if info is None:
            return []
        result: list[TorrentFile] = []
        try:
            storage = info.files()
            num_files = getattr(storage, "num_files", None)
            count = int(num_files()) if callable(num_files) else len(storage)
            # libtorrent 2.1 file_storage 新 API：file_path/file_size/file_flags(index)；
            # 旧绑定使用 file_at(index) 返回带 path/size 的对象。
            use_index_api = callable(getattr(storage, "file_path", None)) and callable(
                getattr(storage, "file_size", None)
            )
            pad_flag = getattr(storage, "flag_pad_file", None)
            file_flags = getattr(storage, "file_flags", None)
            for index in range(count):
                if use_index_api:
                    if pad_flag is not None and callable(file_flags):
                        try:
                            if int(file_flags(index)) & int(pad_flag):
                                continue
                        except Exception:
                            pass
                    raw_path = storage.file_path(index)
                    size = int(storage.file_size(index))
                else:
                    entry = storage.file_at(index) if hasattr(storage, "file_at") else storage[index]
                    if getattr(entry, "pad_file", False):
                        continue
                    raw_path = getattr(entry, "path", None)
                    size = int(getattr(entry, "size", 0))
                if raw_path is None:
                    continue
                if isinstance(raw_path, (bytes, bytearray)):
                    raw_path = bytes(raw_path).decode("utf-8", "replace")
                result.append(TorrentFile(path=str(raw_path), size=size))
        except Exception:
            return result
        return result

    def files(self, btih: str) -> list[TorrentFile]:
        with self._lock:
            handle = self._handles.get(btih)
            if handle is None:
                return []
            return self._files_locked(handle)

    @staticmethod
    def _selector_matches(path: str, selector: str) -> bool:
        normalized = selector.strip().strip("/")
        if not normalized:
            return False
        return path == normalized or path.startswith(normalized + "/")

    def select_files(self, btih: str, selector: str) -> int:
        """单文件/子目录选择：仅下载匹配 selector 的文件，其余文件优先级置 0。"""
        with self._lock:
            handle = self._handles.get(btih)
            if handle is None:
                return 0
            try:
                info = handle.torrent_file()
            except Exception:
                info = None
            if info is None:
                return 0
            files = self._files_locked(handle)
            if not files:
                return 0
            matched = [item.path for item in files if self._selector_matches(item.path, selector)]
            if not matched:
                return 0
            try:
                storage = info.files()
                num_files = getattr(storage, "num_files", None)
                count = int(num_files()) if callable(num_files) else len(storage)
                priorities: list[int] = []
                for index in range(count):
                    raw_path = None
                    try:
                        if callable(getattr(storage, "file_path", None)):
                            raw_path = storage.file_path(index)
                        else:
                            entry = storage.file_at(index) if hasattr(storage, "file_at") else storage[index]
                            raw_path = getattr(entry, "path", None)
                    except Exception:
                        raw_path = None
                    if isinstance(raw_path, (bytes, bytearray)):
                        raw_path = bytes(raw_path).decode("utf-8", "replace")
                    priorities.append(4 if raw_path is not None and self._selector_matches(str(raw_path), selector) else 0)
                handle.prioritize_files(priorities)
                return len(matched)
            except Exception:
                return 0

    def set_sequential_download(self, btih: str, enabled: bool) -> None:
        """开启/关闭顺序下载（边下边转前置条件；普通做种/下载不受影响）。"""
        with self._lock:
            handle = self._handles.get(btih)
            if handle is None:
                return
            method = getattr(handle, "set_sequential_download", None)
            if callable(method):
                try:
                    method(bool(enabled))
                except Exception:
                    pass

    def prefix_info(self, btih: str) -> dict[str, object] | None:
        """返回种子连续已下载前缀口径（供流式转换计算源文件可读字节）。

        `files` 为 `{path, offset, size}`；`contiguous_bytes` 为种子级别连续前缀，
        调用方按源文件起始偏移折算该文件内可读字节。无句柄/无元数据返回 `None`。
        """
        with self._lock:
            handle = self._handles.get(btih)
            if handle is None:
                return None
            try:
                info = handle.torrent_file()
                status = handle.status()
            except Exception:
                return None
            if info is None:
                return None
            try:
                storage = info.files()
                num_pieces_fn = getattr(info, "num_pieces", None)
                piece_len_fn = getattr(info, "piece_length", None)
                num_pieces = int(num_pieces_fn()) if callable(num_pieces_fn) else 0
                piece_size = int(piece_len_fn()) if callable(piece_len_fn) else 0
                contiguous = 0
                for piece in range(num_pieces):
                    try:
                        if handle.have_piece(piece):
                            contiguous += 1
                        else:
                            break
                    except Exception:
                        break
                files: list[dict[str, object]] = []
                num_files_fn = getattr(storage, "num_files", None)
                count = int(num_files_fn()) if callable(num_files_fn) else len(storage)
                offset_fn = getattr(storage, "file_offset", None)
                for index in range(count):
                    try:
                        if callable(getattr(storage, "file_path", None)):
                            raw_path = storage.file_path(index)
                            size = int(storage.file_size(index))
                        else:
                            entry = storage.file_at(index)
                            raw_path = getattr(entry, "path", None)
                            size = int(getattr(entry, "size", 0))
                        offset = int(offset_fn(index)) if callable(offset_fn) else 0
                        if isinstance(raw_path, (bytes, bytearray)):
                            raw_path = bytes(raw_path).decode("utf-8", "replace")
                        files.append({"path": str(raw_path), "offset": offset, "size": size})
                    except Exception:
                        continue
                complete = bool(getattr(status, "is_seeding", False)) or float(
                    getattr(status, "progress", 0.0) or 0.0
                ) >= 1.0
                return {
                    "complete": complete,
                    "piece_size": piece_size,
                    "contiguous_pieces": contiguous,
                    "contiguous_bytes": contiguous * piece_size,
                    "files": files,
                }
            except Exception:
                return None

    def status(self, btih: str) -> TorrentSnapshot | None:
        with self._lock:
            handle = self._handles.get(btih)
            if handle is None:
                return None
            try:
                status = handle.status()
            except Exception as cause:
                return TorrentSnapshot(btih=btih, state="error", error=f"读取状态失败：{cause}")
            # libtorrent 2.1.3 的 torrent_status 没有 errmsg 字段（错误字符串在 error，错误码在 errc）。
            errmsg = str(getattr(status, "errmsg", "") or "").strip()
            if not errmsg:
                errmsg = str(getattr(status, "error", "") or "").strip()
            if not errmsg:
                errc = getattr(status, "errc", None)
                try:
                    if errc is not None and int(errc.value()) != 0:
                        errmsg = str(errc.message() or "").strip()
                except Exception:
                    pass
            has_metadata = bool(getattr(status, "has_metadata", False))
            state_raw = str(getattr(status, "state", "") or "")
            paused = bool(getattr(status, "paused", False))
            if not paused:
                flags = getattr(status, "flags", None)
                paused_flag = getattr(getattr(self._lt, "torrent_flags", None), "paused", None)
                if flags is not None and paused_flag is not None:
                    try:
                        paused = bool(int(flags) & int(paused_flag))
                    except Exception:
                        paused = False
            if errmsg:
                state = "error"
            elif paused:
                state = "paused"
            elif bool(getattr(status, "is_seeding", False)):
                state = "seeding"
            elif not has_metadata:
                state = "fetching_metadata"
            elif "checking" in state_raw.lower():
                state = "checking"
            else:
                state = "downloading"
            total_size = int(getattr(status, "total_wanted", 0) or getattr(status, "total", 0) or 0)
            downloaded = int(getattr(status, "total_done", 0) or 0)
            # total_upload 在会话重启后清零；all_time_upload 含 fastresume 恢复的累计上传量。
            uploaded_raw = getattr(status, "all_time_upload", None)
            if uploaded_raw is None:
                uploaded_raw = getattr(status, "total_upload", 0)
            uploaded = int(uploaded_raw or 0)
            raw_ratio = getattr(status, "ratio", None)
            try:
                ratio = float(raw_ratio) if raw_ratio is not None else -1.0
            except (TypeError, ValueError):
                ratio = -1.0
            # libtorrent 2.1.3 的 torrent_status 也没有 ratio 字段：按已上传/已下载计算分享率。
            if ratio < 0:
                ratio = uploaded / downloaded if downloaded > 0 else 0.0
            try:
                progress = float(getattr(status, "progress", 0.0))
            except (TypeError, ValueError):
                progress = 0.0
            snapshot = TorrentSnapshot(
                btih=btih,
                state=state,
                name=str(getattr(status, "name", "") or ""),
                has_metadata=has_metadata,
                progress=max(0.0, min(1.0, progress)),
                total_size=total_size,
                downloaded_bytes=downloaded,
                uploaded_bytes=uploaded,
                ratio=max(0.0, ratio),
                dl_rate=int(getattr(status, "download_rate", 0) or 0),
                ul_rate=int(getattr(status, "upload_rate", 0) or 0),
                num_peers=int(getattr(status, "num_peers", 0) or 0),
                num_seeds=int(getattr(status, "num_seeds", 0) or 0),
                error=errmsg or None,
                files=self._files_locked(handle) if has_metadata else [],
            )
            return snapshot

    def _set_flag(self, handle: Any, set_name: str, clear_name: str) -> None:
        """2.x 优先 pause()/resume()；不可用时退回 torrent_flags 位操作。"""
        flags = getattr(self._lt, "torrent_flags", None)
        try:
            flag = getattr(flags, set_name)
            clear = getattr(flags, clear_name)
            handle.unset_flags(clear)
            handle.set_flags(flag)
        except Exception:
            pass

    def pause(self, btih: str) -> None:
        with self._lock:
            handle = self._handles.get(btih)
            if handle is None:
                return
            method = getattr(handle, "pause", None)
            try:
                if callable(method):
                    method()
                else:
                    self._set_flag(handle, "paused", "auto_managed")
            except Exception:
                self._set_flag(handle, "paused", "auto_managed")

    def resume(self, btih: str) -> None:
        with self._lock:
            handle = self._handles.get(btih)
            if handle is None:
                return
            method = getattr(handle, "resume", None)
            try:
                if callable(method):
                    method()
                else:
                    self._set_flag(handle, "auto_managed", "paused")
            except Exception:
                self._set_flag(handle, "auto_managed", "paused")
            # 从暂停/下载队列恢复的任务尽快补发一次 DHT announce（暂停期间 kicker 不理会）。
            kick_state = getattr(self, "_kick_state", None)
            if kick_state is not None:
                kick_state[btih] = time.monotonic() + _KICK_RESUME_DELAY

    def recheck(self, btih: str) -> None:
        with self._lock:
            handle = self._handles.get(btih)
            if handle is None:
                return
            method = getattr(handle, "force_recheck", None)
            if callable(method):
                method()

    def remove(self, btih: str) -> None:
        with self._lock:
            handle = self._handles.pop(btih, None)
            kick_state = getattr(self, "_kick_state", None)
            if kick_state is not None:
                kick_state.pop(btih, None)
            magnets = getattr(self, "_magnets", None)
            if magnets is not None:
                magnets.pop(btih, None)
            tracker_added = getattr(self, "_tracker_added", None)
            if tracker_added is not None:
                tracker_added.pop(btih, None)
            if handle is not None:
                try:
                    self._session.remove_torrent(handle)
                except Exception:
                    pass
            try:
                self._fastresume_path(btih).unlink(missing_ok=True)
            except OSError:
                pass

    def set_limits(self, btih: str, download_limit: int, upload_limit: int) -> None:
        with self._lock:
            handle = self._handles.get(btih)
            if handle is not None:
                self._apply_limits(handle, download_limit, upload_limit)

    def set_global_limits(self, download_limit: int, upload_limit: int) -> None:
        with self._lock:
            values = {
                "download_rate_limit": max(0, int(download_limit)),
                "upload_rate_limit": max(0, int(upload_limit)),
            }
            try:
                self._session.apply_settings(values)
            except Exception as cause:
                raise EngineError(f"应用全局限速失败：{cause}") from cause

    @staticmethod
    def _resume_hash(params: Any) -> str | None:
        """从 add_torrent_params 提取 v1 info hash（40 位小写 hex）。"""
        if params is None:
            return None
        candidates: list[Any] = []
        try:
            hashes = getattr(params, "info_hashes", None)
            if hashes is not None:
                candidates.append(getattr(hashes, "v1", None))
        except Exception:
            pass
        candidates.append(getattr(params, "info_hash", None))
        for candidate in candidates:
            if candidate is None:
                continue
            try:
                text = str(candidate)
            except Exception:
                continue
            if len(text) == 40 and all(ch in "0123456789abcdefABCDEF" for ch in text):
                return text.lower()
        return None

    def save_fastresume(self, btih: str) -> bool:
        """异步请求 resume data 并落盘（libtorrent 2.1：save_resume_data → pop_alerts）。"""
        with self._lock:
            handle = self._handles.get(btih)
            if handle is None:
                return False
            lt = self._lt
            requester = getattr(handle, "save_resume_data", None)
            if not callable(requester):
                return False
            # libtorrent 2.x 默认 resume data 不含 info 字典；必须带 save_info_dict 才能在重启后
            # 无 peer 时仍恢复元数据并校验本地数据进入做种。
            flags = getattr(getattr(lt, "save_resume_flags_t", None), "save_info_dict", None)
            try:
                if flags is not None:
                    requester(flags)
                else:
                    requester()
            except TypeError:
                try:
                    requester()
                except Exception:
                    return False
            except Exception:
                return False
            deadline = time.monotonic() + 2.0
            data: bytes | None = None
            pop_alerts = getattr(self._session, "pop_alerts", None)
            write_buf = getattr(lt, "write_resume_data_buf", None)
            while time.monotonic() < deadline and data is None:
                alerts: list[Any] = []
                if callable(pop_alerts):
                    try:
                        alerts = list(pop_alerts() or [])
                    except Exception:
                        alerts = []
                for alert in alerts:
                    name = type(alert).__name__
                    if "save_resume_data_failed_alert" in name:
                        return False
                    if "save_resume_data_alert" not in name:
                        continue
                    params = getattr(alert, "params", None)
                    alert_hash = self._resume_hash(params)
                    if alert_hash is not None and alert_hash != btih:
                        continue
                    raw: Any = None
                    try:
                        if callable(write_buf) and params is not None:
                            raw = write_buf(params)
                        elif params is not None:
                            raw = lt.bencode(params)
                        else:
                            raw = getattr(alert, "resume_data", None)
                    except Exception:
                        raw = getattr(alert, "resume_data", None)
                    if isinstance(raw, (bytes, bytearray)):
                        data = bytes(raw)
                        break
                if data is None:
                    time.sleep(0.02)
            if not data:
                return False
            try:
                _atomic_write(self._fastresume_path(btih), data)
                return True
            except Exception:
                return False

    def close(self) -> None:
        stop_event = getattr(self, "_stop_event", None)
        if stop_event is not None:
            stop_event.set()
        kicker = getattr(self, "_kicker", None)
        if kicker is not None and kicker.is_alive():
            kicker.join(timeout=2.0)
        with self._lock:
            for btih in list(self._handles):
                self.save_fastresume(btih)
            self._handles.clear()
            kick_state = getattr(self, "_kick_state", None)
            if kick_state is not None:
                kick_state.clear()


class UnavailableEngine:
    """未安装 libtorrent 时的兜底：应用可启动，添加任务 fail loud。"""

    ready = False
    supports_streaming = False

    def __init__(self, reason: str = "libtorrent 未安装") -> None:
        # reason 仅用于内部排障 / 日志，不拼进对外错误文案。
        self.reason = reason

    def _raise(self) -> None:
        raise EngineError(ENGINE_UNAVAILABLE_MSG)

    def add(self, btih: str, magnet: str, save_path: Path, **_: Any) -> None:
        self._raise()

    def status(self, btih: str) -> TorrentSnapshot | None:
        return None

    def files(self, btih: str) -> list[TorrentFile]:
        return []

    def select_files(self, btih: str, selector: str) -> int:
        return 0

    def set_sequential_download(self, btih: str, enabled: bool) -> None:
        return None

    def prefix_info(self, btih: str) -> dict[str, object] | None:
        return None

    def pause(self, btih: str) -> None:
        self._raise()

    def resume(self, btih: str) -> None:
        self._raise()

    def recheck(self, btih: str) -> None:
        self._raise()

    def remove(self, btih: str) -> None:
        return None

    def set_limits(self, btih: str, download_limit: int, upload_limit: int) -> None:
        return None

    def set_global_limits(self, download_limit: int, upload_limit: int) -> None:
        return None

    def save_fastresume(self, btih: str) -> bool:
        return False

    def close(self) -> None:
        return None


class FakeTorrentEngine:
    """测试/本地开发用内存引擎：状态可编程推进，不访问网络。"""

    ready = True
    supports_streaming = False

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings
        self._lock = threading.RLock()
        self._snapshots: dict[str, TorrentSnapshot] = {}
        self.added: list[str] = []
        self.removed: list[str] = []
        self.seed_modes: dict[str, bool] = {}
        self.torrent_files: dict[str, str] = {}
        self.selections: dict[str, str] = {}
        self.sequential: dict[str, bool] = {}
        self.prefix_infos: dict[str, dict[str, object]] = {}
        self.global_download_limit = 0
        self.global_upload_limit = 0
        self.extra_trackers = list(DEFAULT_PUBLIC_TRACKERS)
        self.auto_public_trackers = True

    def add(
        self,
        btih: str,
        magnet: str,
        save_path: Path,
        *,
        paused: bool = False,
        download_limit: int = 0,
        upload_limit: int = 0,
        restore_fastresume: bool = True,
        seed_mode: bool = False,
        torrent_file: Path | None = None,
    ) -> None:
        with self._lock:
            save_path.mkdir(parents=True, exist_ok=True)
            self.seed_modes[btih] = bool(seed_mode)
            if torrent_file is not None and Path(torrent_file).is_file():
                self.torrent_files[btih] = str(torrent_file)
            if btih in self._snapshots:
                if paused:
                    self._snapshots[btih].state = "paused"
                return
            snapshot = TorrentSnapshot(
                btih=btih,
                state="seeding" if seed_mode and not paused else ("paused" if paused else "fetching_metadata"),
                name=btih,
                has_metadata=bool(seed_mode),
                progress=1.0 if seed_mode and not paused else 0.0,
            )
            self._snapshots[btih] = snapshot
            self.added.append(btih)

    def set_snapshot(self, btih: str, **updates: Any) -> None:
        with self._lock:
            snapshot = self._snapshots.get(btih)
            if snapshot is None:
                snapshot = TorrentSnapshot(btih=btih)
                self._snapshots[btih] = snapshot
            for key, value in updates.items():
                setattr(snapshot, key, value)

    def complete(self, btih: str, *, files: list[TorrentFile] | None = None) -> None:
        with self._lock:
            snapshot = self._snapshots.get(btih)
            if snapshot is None:
                snapshot = TorrentSnapshot(btih=btih)
                self._snapshots[btih] = snapshot
            total = sum(f.size for f in files) if files else max(snapshot.total_size, 1)
            snapshot.state = "seeding"
            snapshot.has_metadata = True
            snapshot.progress = 1.0
            snapshot.total_size = total
            snapshot.downloaded_bytes = total
            if files is not None:
                snapshot.files = list(files)

    def status(self, btih: str) -> TorrentSnapshot | None:
        with self._lock:
            snapshot = self._snapshots.get(btih)
            return copy.deepcopy(snapshot) if snapshot is not None else None

    def files(self, btih: str) -> list[TorrentFile]:
        with self._lock:
            snapshot = self._snapshots.get(btih)
            return list(snapshot.files) if snapshot is not None else []

    def select_files(self, btih: str, selector: str) -> int:
        with self._lock:
            snapshot = self._snapshots.get(btih)
            if snapshot is None or not snapshot.has_metadata:
                return 0
            normalized = selector.strip().strip("/")
            matched = [
                item for item in snapshot.files
                if item.path == normalized or item.path.startswith(normalized + "/")
            ]
            if not matched:
                return 0
            self.selections[btih] = normalized
            return len(matched)

    def set_sequential_download(self, btih: str, enabled: bool) -> None:
        with self._lock:
            self.sequential[btih] = bool(enabled)

    def prefix_info(self, btih: str) -> dict[str, object] | None:
        with self._lock:
            return copy.deepcopy(self.prefix_infos.get(btih)) if btih in self.prefix_infos else None

    def pause(self, btih: str) -> None:
        with self._lock:
            if btih in self._snapshots:
                self._snapshots[btih].state = "paused"

    def resume(self, btih: str) -> None:
        with self._lock:
            snapshot = self._snapshots.get(btih)
            if snapshot is not None and snapshot.state == "paused":
                snapshot.state = "seeding" if snapshot.progress >= 1.0 else "downloading"

    def recheck(self, btih: str) -> None:
        with self._lock:
            snapshot = self._snapshots.get(btih)
            if snapshot is not None:
                snapshot.state = "checking"

    def remove(self, btih: str) -> None:
        with self._lock:
            self._snapshots.pop(btih, None)
            self.removed.append(btih)

    def set_limits(self, btih: str, download_limit: int, upload_limit: int) -> None:
        return None

    def set_global_limits(self, download_limit: int, upload_limit: int) -> None:
        self.global_download_limit = int(download_limit)
        self.global_upload_limit = int(upload_limit)

    def set_extra_trackers(
        self, extra_trackers: list[str], auto_public_trackers: bool = True
    ) -> int:
        self.extra_trackers = list(extra_trackers)
        self.auto_public_trackers = bool(auto_public_trackers)
        return 0

    def save_fastresume(self, btih: str) -> bool:
        return False

    def close(self) -> None:
        return None


def create_engine(settings: Settings) -> TorrentEngine:
    """优先构造真实 libtorrent 引擎；失败时返回 UnavailableEngine（不阻断应用启动）。"""
    try:
        return LibtorrentEngine(settings)
    except EngineError as cause:
        return UnavailableEngine(str(cause))
