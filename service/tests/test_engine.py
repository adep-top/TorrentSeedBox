from __future__ import annotations

from typing import Any

from app.engine import LibtorrentEngine, TorrentFile


class _FakeStorageNew:
    """模拟 libtorrent 2.1 file_storage（index 式 API，含 pad 文件）。"""

    flag_pad_file = 1

    def __init__(self, entries: list[tuple[str, int, int]]) -> None:
        self._entries = entries

    def num_files(self) -> int:
        return len(self._entries)

    def file_path(self, index: int) -> str:
        return self._entries[index][0]

    def file_size(self, index: int) -> int:
        return self._entries[index][1]

    def file_flags(self, index: int) -> int:
        return self._entries[index][2]


class _FakeTorrentInfo:
    def __init__(self, storage: Any) -> None:
        self._storage = storage

    def files(self) -> Any:
        return self._storage


class _FakeHandle:
    def __init__(self, info: Any) -> None:
        self._info = info

    def torrent_file(self) -> Any:
        return self._info


def test_files_supports_libtorrent_21_index_api_and_skips_pad() -> None:
    engine = object.__new__(LibtorrentEngine)
    storage = _FakeStorageNew(
        [
            ("D12 Sample/payload.bin", 2_097_152, 0),
            ("D12 Sample/readme.txt", 117, 0),
            ("D12 Sample/.pad/32651", 32_651, 1),
        ]
    )
    result = engine._files_locked(_FakeHandle(_FakeTorrentInfo(storage)))
    assert result == [
        TorrentFile(path="D12 Sample/payload.bin", size=2_097_152),
        TorrentFile(path="D12 Sample/readme.txt", size=117),
    ]


def test_files_returns_empty_without_metadata_or_on_error() -> None:
    engine = object.__new__(LibtorrentEngine)

    class _NoInfo:
        def torrent_file(self) -> Any:
            return None

    class _Broken:
        def torrent_file(self) -> Any:
            raise RuntimeError("no metadata")

    class _BrokenStorage:
        def num_files(self) -> int:
            raise RuntimeError("boom")

    assert engine._files_locked(_NoInfo()) == []
    assert engine._files_locked(_Broken()) == []
    assert engine._files_locked(_FakeHandle(_FakeTorrentInfo(_BrokenStorage()))) == []


class _Hash:
    def __init__(self, value: str) -> None:
        self._value = value

    def __str__(self) -> str:
        return self._value


class _Params:
    def __init__(self, btih: str) -> None:
        self.info_hash = _Hash(btih)
        self.info_hashes = None


class save_resume_data_alert:
    def __init__(self, params: _Params) -> None:
        self.params = params
        self.resume_data = b""


class save_resume_data_failed_alert:
    def __init__(self, params: _Params | None = None) -> None:
        self.params = params


class _SaveFlags:
    save_info_dict = "save-info-dict"


class _FakeLt:
    save_resume_flags_t = _SaveFlags

    @staticmethod
    def write_resume_data_buf(params: _Params) -> bytes:
        assert isinstance(params, _Params)
        return b"resume-bytes-v1"

    @staticmethod
    def bencode(params: _Params) -> bytes:
        return b"bencoded-fallback"


class _FakeSession:
    def __init__(self, batches: list[list[Any]]) -> None:
        self._batches = list(batches)

    def pop_alerts(self) -> list[Any]:
        if self._batches:
            return self._batches.pop(0)
        return []


class _ResumeHandle:
    def __init__(self) -> None:
        self.calls = 0
        self.last_flag: Any = None

    def save_resume_data(self, flag: Any = None) -> None:
        self.calls += 1
        self.last_flag = flag


def _engine_for_resume(
    tmp_path: Any, btih: str, batches: list[list[Any]]
) -> tuple[LibtorrentEngine, _ResumeHandle]:
    import threading

    handle = _ResumeHandle()
    engine = object.__new__(LibtorrentEngine)
    engine._lock = threading.RLock()
    engine._handles = {btih: handle}
    engine._lt = _FakeLt
    engine._session = _FakeSession(batches)
    engine._state_dir = tmp_path
    return engine, handle


def test_save_fastresume_writes_alert_payload_for_matching_hash(tmp_path: Any) -> None:
    btih = "b" * 40
    engine, handle = _engine_for_resume(
        tmp_path, btih, [[save_resume_data_alert(_Params(btih))]]
    )
    assert engine.save_fastresume(btih) is True
    assert handle.calls == 1
    assert handle.last_flag == "save-info-dict"
    assert (tmp_path / f"{btih}.fastresume").read_bytes() == b"resume-bytes-v1"


def test_save_fastresume_failed_alert_and_missing_handle(tmp_path: Any) -> None:
    btih = "c" * 40
    engine, _handle = _engine_for_resume(
        tmp_path, btih, [[save_resume_data_failed_alert(_Params(btih))]]
    )
    assert engine.save_fastresume(btih) is False
    assert not (tmp_path / f"{btih}.fastresume").exists()
    assert engine.save_fastresume("d" * 40) is False


class _SeedFlags:
    seed_mode = 8
    paused = 1


class _SeedParams:
    def __init__(self) -> None:
        self.save_path: str | None = None
        self.flags = 2


class _SeedLt:
    torrent_flags = _SeedFlags

    @staticmethod
    def parse_magnet_uri(_magnet: str) -> _SeedParams:
        return _SeedParams()


class _SeedHandle:
    def __init__(self) -> None:
        self.paused = False
        self.unset_flags_called: list[int] = []
        self.download_limit = -1
        self.upload_limit = -1

    def pause(self) -> None:
        self.paused = True

    def unset_flags(self, flag: int) -> None:
        self.unset_flags_called.append(flag)

    def set_download_limit(self, value: int) -> None:
        self.download_limit = value

    def set_upload_limit(self, value: int) -> None:
        self.upload_limit = value


class _SeedSession:
    def __init__(self) -> None:
        self.params: _SeedParams | None = None

    def add_torrent(self, params: _SeedParams) -> _SeedHandle:
        self.params = params
        return _SeedHandle()


def test_add_sets_seed_mode_flag_when_requested(tmp_path: Any) -> None:
    import threading

    btih = "a" * 40
    engine = object.__new__(LibtorrentEngine)
    engine._lock = threading.RLock()
    engine._handles = {}
    engine._lt = _SeedLt
    engine._session = _SeedSession()
    engine._state_dir = tmp_path
    save_path = tmp_path / "data" / btih
    engine.add(btih, f"magnet:?xt=urn:btih:{btih}", save_path, seed_mode=True)
    params = engine._session.params
    assert params is not None
    assert params.flags == 2 | 8
    assert params.save_path == str(save_path)
    assert btih in engine._handles
