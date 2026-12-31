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
    import time

    btih = "a" * 40
    engine = object.__new__(LibtorrentEngine)
    engine._lock = threading.RLock()
    engine._handles = {}
    engine._lt = _SeedLt
    engine._session = _SeedSession()
    engine._state_dir = tmp_path
    engine._kick_state = {}
    save_path = tmp_path / "data" / btih
    before = time.monotonic()
    engine.add(btih, f"magnet:?xt=urn:btih:{btih}", save_path, seed_mode=True)
    params = engine._session.params
    assert params is not None
    assert params.flags == 2 | 8
    assert params.save_path == str(save_path)
    assert btih in engine._handles
    # 新增任务应安排首次 DHT 补发（延迟约 2.5s）。
    assert before + 2.0 < engine._kick_state[btih] <= time.monotonic() + 2.6


class _KickStatus:
    def __init__(self, **values: Any) -> None:
        self.paused = False
        self.is_seeding = False
        self.has_metadata = False
        self.progress = 0.0
        self.num_peers = 0
        for key, value in values.items():
            setattr(self, key, value)


class _KickHandle:
    def __init__(self, status: _KickStatus) -> None:
        self._status = status
        self.forced = 0

    def status(self) -> _KickStatus:
        return self._status

    def force_dht_announce(self) -> None:
        self.forced += 1


def _engine_for_kick(handles: dict[str, _KickHandle], due: dict[str, float]) -> LibtorrentEngine:
    import threading

    engine = object.__new__(LibtorrentEngine)
    engine._lock = threading.RLock()
    engine._handles = dict(handles)
    engine._kick_state = dict(due)
    return engine


def test_kick_forces_dht_announce_for_missing_metadata_and_respects_due() -> None:
    handle = _KickHandle(_KickStatus())
    engine = _engine_for_kick({"h1": handle}, {"h1": 100.0})
    assert engine._kick_announces(now=99.0) == 0
    assert handle.forced == 0
    assert engine._kick_announces(now=100.0) == 1
    assert handle.forced == 1
    assert engine._kick_state["h1"] == 100.0 + 15.0
    # 未到下次时间不再补发
    assert engine._kick_announces(now=110.0) == 0
    assert handle.forced == 1


def test_kick_skips_paused_seeding_and_kicks_stalled_without_peers() -> None:
    paused = _KickHandle(_KickStatus(paused=True))
    seeding = _KickHandle(_KickStatus(is_seeding=True, has_metadata=True, progress=1.0))
    with_peers = _KickHandle(_KickStatus(has_metadata=True, progress=0.5, num_peers=2))
    stalled = _KickHandle(_KickStatus(has_metadata=True, progress=0.5, num_peers=0))
    engine = _engine_for_kick(
        {"p": paused, "s": seeding, "w": with_peers, "t": stalled},
        {"p": 0.0, "s": 0.0, "w": 0.0, "t": 0.0},
    )
    assert engine._kick_announces(now=50.0) == 1
    assert paused.forced == 0
    assert seeding.forced == 0
    assert with_peers.forced == 0
    assert stalled.forced == 1
    assert engine._kick_state["t"] == 50.0 + 30.0
    assert engine._kick_state["w"] == 50.0 + 30.0


class _StatusLt:
    class torrent_flags:
        paused = 1


class _StatusSnapshot:
    def __init__(self, **fields: Any) -> None:
        self.__dict__.update(fields)


class _StatusHandle:
    def __init__(self, snapshot: _StatusSnapshot) -> None:
        self._snapshot = snapshot

    def status(self) -> _StatusSnapshot:
        return self._snapshot

    def torrent_file(self) -> Any:
        return None


def _engine_for_status(btih: str, snapshot: _StatusSnapshot) -> LibtorrentEngine:
    import threading

    engine = object.__new__(LibtorrentEngine)
    engine._lock = threading.RLock()
    engine._handles = {btih: _StatusHandle(snapshot)}
    engine._lt = _StatusLt
    return engine


def _lt_213_seed_status(**overrides: Any) -> _StatusSnapshot:
    # 对齐 libtorrent 2.1.3：torrent_status 没有 ratio / errmsg 字段
    fields: dict[str, Any] = {
        "has_metadata": True,
        "state": "seeding",
        "paused": False,
        "flags": 0,
        "is_seeding": True,
        "total_wanted": 1000,
        "total_done": 1000,
        "total_upload": 10,
        "all_time_upload": 250,
        "progress": 1.0,
        "name": "Sample",
        "download_rate": 0,
        "upload_rate": 0,
        "num_peers": 0,
        "num_seeds": 0,
        "error": "",
        "errc": None,
    }
    fields.update(overrides)
    return _StatusSnapshot(**fields)


def test_status_computes_ratio_when_libtorrent_213_lacks_ratio_attr() -> None:
    btih = "e" * 40
    engine = _engine_for_status(btih, _lt_213_seed_status())
    snapshot = engine.status(btih)
    assert snapshot is not None
    assert snapshot.state == "seeding"
    assert snapshot.uploaded_bytes == 250
    assert snapshot.ratio == 0.25
    assert snapshot.error is None


def test_status_uses_all_time_upload_and_falls_back_to_total_upload() -> None:
    btih = "1" * 40
    snapshot_obj = _lt_213_seed_status(total_upload=40, total_done=1000, total_wanted=1000)
    del snapshot_obj.__dict__["all_time_upload"]
    snapshot = _engine_for_status(btih, snapshot_obj).status(btih)
    assert snapshot is not None
    assert snapshot.uploaded_bytes == 40
    assert snapshot.ratio == 0.04


def test_status_reads_error_string_when_libtorrent_213_lacks_errmsg_attr() -> None:
    btih = "f" * 40
    engine = _engine_for_status(
        btih,
        _lt_213_seed_status(
            state="downloading",
            is_seeding=False,
            progress=0.5,
            total_done=500,
            error="disk I/O error",
        ),
    )
    snapshot = engine.status(btih)
    assert snapshot is not None
    assert snapshot.state == "error"
    assert snapshot.error == "disk I/O error"
    assert snapshot.ratio == 0.5


def test_fake_engine_records_sequential_and_prefix_info() -> None:
    from app.engine import FakeTorrentEngine

    fake = FakeTorrentEngine()
    fake.set_sequential_download("abc" * 10, True)
    assert fake.sequential["abc" * 10] is True
    assert fake.prefix_info("abc" * 10) is None

    fake.prefix_infos["abc" * 10] = {
        "complete": False,
        "piece_size": 16384,
        "contiguous_pieces": 3,
        "contiguous_bytes": 3 * 16384,
        "files": [{"path": "game/update.nsz", "offset": 0, "size": 100_000}],
    }
    info = fake.prefix_info("abc" * 10)
    assert info is not None
    assert info["contiguous_bytes"] == 3 * 16384
    files = info["files"]
    assert isinstance(files, list)
    assert isinstance(files[0], dict)
    assert files[0]["path"] == "game/update.nsz"
