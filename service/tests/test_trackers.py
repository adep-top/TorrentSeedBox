from __future__ import annotations

import threading
from typing import Any
from urllib.parse import parse_qs, unquote

import pytest

from app.engine import LibtorrentEngine
from app.settings import SettingsService
from app.trackers import (
    DEFAULT_PUBLIC_TRACKERS,
    TrackerListError,
    append_trackers_to_magnet,
    magnet_tracker_urls,
    normalize_tracker_list,
)


def _params(magnet: str) -> Any:
    class _P:
        def __init__(self) -> None:
            self.save_path: str | None = None
            self.flags = 0
            self.trackers: list[str] = []
            self.tracker_tiers: list[int] = []

        def add_tracker(self, url: str) -> None:
            self.trackers.append(url)
            self.tracker_tiers.append(0)

    p = _P()
    query = magnet.strip()[len("magnet:?") :] if "?" in magnet else ""
    for key, values in parse_qs(query).items():
        if key.lower() == "tr":
            for value in values:
                p.add_tracker(unquote(value))
    return p


class _Handle:
    def __init__(self) -> None:
        self.trackers: list[tuple[str, int]] = []
        self.reannounced: list[Any] = []
        self.paused = False
        self.forced_dht = 0

    def pause(self) -> None:
        self.paused = True

    def unset_flags(self, _flag: int) -> None:
        return None

    def set_download_limit(self, _value: int) -> None:
        return None

    def set_upload_limit(self, _value: int) -> None:
        return None

    def add_tracker(self, url: str, tier: int = 0) -> bool:
        self.trackers.append((url, tier))
        return True

    def force_reannounce(self, _seconds: int = 0) -> None:
        self.reannounced.append(_seconds)

    def force_dht_announce(self) -> None:
        self.forced_dht += 1

    def status(self) -> Any:
        class _S:
            paused = False
            is_seeding = False
            has_metadata = False
            progress = 0.0
            num_peers = 0

        return _S()


class _Session:
    def __init__(self, handle: _Handle) -> None:
        self.handle = handle
        self.params: list[Any] = []

    def add_torrent(self, params: Any) -> _Handle:
        self.params.append(params)
        return self.handle


class _LT:
    torrent_flags = type("F", (), {"seed_mode": 8, "paused": 1})

    def __init__(self, resume_params: Any | None = None) -> None:
        self.resume_params = resume_params

    def parse_magnet_uri(self, magnet: str) -> Any:
        return _params(magnet)

    def read_resume_data(self, _data: bytes) -> Any:
        if self.resume_params is None:
            raise RuntimeError("no resume")
        return self.resume_params


def _engine(
    tmp_path: Any,
    *,
    extra: list[str] | None = None,
    auto: bool = True,
    dht: bool = True,
    lt: _LT | None = None,
    handle: _Handle | None = None,
) -> LibtorrentEngine:
    engine = object.__new__(LibtorrentEngine)
    engine._lock = threading.RLock()
    engine._handles = {}
    engine._lt = lt or _LT()
    engine._session = _Session(handle or _Handle())
    engine._state_dir = tmp_path
    engine._kick_state = {}
    engine._magnets = {}
    engine._tracker_added = {}
    engine._extra_trackers = list(DEFAULT_PUBLIC_TRACKERS if extra is None else extra)
    engine._auto_public_trackers = auto
    engine._dht_enabled = dht
    return engine


def test_normalize_tracker_list_validates_and_dedupes() -> None:
    result = normalize_tracker_list(
        [
            " https://tracker.example.org:443/announce ",
            "HTTPS://TRACKER.EXAMPLE.ORG:443/announce/",
            "",
            "udp://tracker.example.net:6969/announce",
        ]
    )
    assert result == [
        "https://tracker.example.org:443/announce",
        "udp://tracker.example.net:6969/announce",
    ]
    for bad in (
        "ftp://example.org/announce",
        "not-a-url",
        "http://example.org:99999/announce",
        "http://example.org/announce with space",
        "http:///announce",
        [f"https://t{i}.example.org/announce" for i in range(21)],
        "https://ok.example.org/announce",
        123,
    ):
        with pytest.raises(TrackerListError):
            normalize_tracker_list(bad)  # type: ignore[arg-type]


def test_append_trackers_to_magnet_dedupes_and_quotes() -> None:
    magnet = "magnet:?xt=urn:btih:" + "a" * 40 + "&tr=http%3A%2F%2Fold.example.com%2Fannounce"
    assert magnet_tracker_urls(magnet) == ["http://old.example.com/announce"]
    augmented = append_trackers_to_magnet(
        magnet, ["http://old.example.com/announce", "udp://tracker.example.net:6969/announce"]
    )
    assert augmented.count("tr=") == 2
    assert "tr=udp%3A%2F%2Ftracker.example.net%3A6969%2Fannounce" in augmented


def test_add_merges_trackers_into_params_with_tier_and_dedupe(tmp_path: Any) -> None:
    extra = [
        "https://tracker.example.org:443/announce",
        "udp://tracker.example.net:6969/announce",
    ]
    engine = _engine(tmp_path, extra=extra)
    btih = "a" * 40
    magnet = f"magnet:?xt=urn:btih:{btih}&tr=https%3A%2F%2Ftracker.example.org%3A443%2Fannounce"
    engine.add(btih, magnet, tmp_path / "data" / btih)
    params = engine._session.params[0]
    assert params.trackers == [
        "https://tracker.example.org:443/announce",
        "udp://tracker.example.net:6969/announce",
    ]
    assert params.tracker_tiers == [0, 1]
    assert engine._tracker_added[btih] == {
        "https://tracker.example.org:443/announce",
        "udp://tracker.example.net:6969/announce",
    }


def test_add_falls_back_to_magnet_augmentation_when_params_readonly(tmp_path: Any) -> None:
    class _ReadonlyParams:
        def __init__(self, magnet: str) -> None:
            self.save_path: str | None = None
            self.flags = 0
            self.tracker_tiers: list[int] = []
            self._trackers: list[str] = []
            query = magnet.strip()[len("magnet:?") :] if "?" in magnet else ""
            for key, values in parse_qs(query).items():
                if key.lower() == "tr":
                    for value in values:
                        self._trackers.append(unquote(value))

        @property
        def trackers(self) -> list[str]:
            return list(self._trackers)

        @trackers.setter
        def trackers(self, _value: Any) -> None:
            raise AttributeError("read-only")

    class _ReadonlyLT(_LT):
        def parse_magnet_uri(self, magnet: str) -> Any:
            return _ReadonlyParams(magnet)

    engine = _engine(tmp_path, extra=["https://tracker.example.org/announce"], lt=_ReadonlyLT())
    btih = "b" * 40
    engine.add(btih, f"magnet:?xt=urn:btih:{btih}", tmp_path / "data" / btih)
    params = engine._session.params[0]
    assert params.trackers == ["https://tracker.example.org/announce"]


def test_auto_flag_restricts_append_to_missing_tr_or_dht_disabled(tmp_path: Any) -> None:
    btih = "c" * 40
    magnet_with_tr = f"magnet:?xt=urn:btih:{btih}&tr=http%3A%2F%2Fold.example.com%2Fannounce"
    magnet_without_tr = f"magnet:?xt=urn:btih:{btih}"
    extra = ["https://tracker.example.org/announce"]

    engine = _engine(tmp_path, extra=extra, auto=False, dht=True)
    engine.add(btih, magnet_with_tr, tmp_path / "d1")
    assert engine._session.params[0].trackers == ["http://old.example.com/announce"]
    assert engine._tracker_added[btih] == set()

    btih2 = "d" * 40
    engine.add(btih2, magnet_without_tr, tmp_path / "d2")
    assert engine._session.params[1].trackers == ["https://tracker.example.org/announce"]

    btih3 = "e" * 40
    engine_dht_off = _engine(tmp_path, extra=extra, auto=False, dht=False)
    engine_dht_off.add(btih3, magnet_with_tr, tmp_path / "d3")
    assert engine_dht_off._session.params[0].trackers == [
        "http://old.example.com/announce",
        "https://tracker.example.org/announce",
    ]


def test_add_applies_trackers_to_fastresume_params(tmp_path: Any) -> None:
    btih = "f" * 40
    resume_params = _params(f"magnet:?xt=urn:btih:{btih}")
    resume_params.trackers = ["http://old.example.com/announce"]
    resume_params.tracker_tiers = [0]
    path = tmp_path / f"{btih}.fastresume"
    path.write_bytes(b"resume")
    engine = _engine(
        tmp_path,
        extra=["https://tracker.example.org/announce"],
        lt=_LT(resume_params=resume_params),
    )
    engine.add(btih, f"magnet:?xt=urn:btih:{btih}", tmp_path / "data" / btih)
    params = engine._session.params[0]
    assert params.trackers == [
        "http://old.example.com/announce",
        "https://tracker.example.org/announce",
    ]
    assert params.tracker_tiers == [0, 1]


def test_kick_adds_public_trackers_to_existing_handle_once(tmp_path: Any) -> None:
    handle = _Handle()
    extra = ["https://tracker.example.org/announce", "udp://tracker.example.net:6969/announce"]
    engine = _engine(tmp_path, extra=extra, auto=True, handle=handle)
    btih = "1" * 40
    engine._handles = {btih: handle}
    engine._magnets = {btih: f"magnet:?xt=urn:btih:{btih}"}
    engine._tracker_added = {btih: set()}
    engine._kick_state = {btih: 0.0}

    assert engine._kick_announces(now=100.0) == 1
    assert handle.trackers == [
        ("https://tracker.example.org/announce", 1),
        ("udp://tracker.example.net:6969/announce", 1),
    ]
    assert handle.reannounced == [60]
    assert handle.forced_dht == 1

    # 下一轮补发不再重复 add_tracker/force_reannounce，但仍补发 DHT announce
    assert engine._kick_announces(now=200.0) == 1
    assert len(handle.trackers) == 2
    assert handle.reannounced == [60]
    assert handle.forced_dht == 2


def test_settings_validation_and_hot_apply_extra_trackers(client: Any, engine: Any) -> None:
    initial = client.get("/api/settings", headers=_signed("GET", "/api/settings"))
    assert initial.status_code == 200
    values = initial.json()["settings"]
    assert values["bt.auto_public_trackers"] is True
    assert values["bt.extra_trackers"] == DEFAULT_PUBLIC_TRACKERS

    response = client.put(
        "/api/settings",
        json={
            "settings": {
                "bt.extra_trackers": [
                    "https://tracker.example.org:443/announce",
                    "udp://tracker.example.net:6969/announce",
                ],
                "bt.auto_public_trackers": False,
            }
        },
        headers=_signed("PUT", "/api/settings"),
    )
    assert response.status_code == 200, response.text
    assert response.json()["settings"]["bt.extra_trackers"] == [
        "https://tracker.example.org:443/announce",
        "udp://tracker.example.net:6969/announce",
    ]
    assert response.json()["settings"]["bt.auto_public_trackers"] is False
    assert engine.extra_trackers == [
        "https://tracker.example.org:443/announce",
        "udp://tracker.example.net:6969/announce",
    ]
    assert engine.auto_public_trackers is False

    for bad in (
        ["ftp://tracker.example.org/announce"],
        ["not-a-url"],
        "https://tracker.example.org/announce",
        [f"https://t{i}.example.org/announce" for i in range(21)],
    ):
        bad_response = client.put(
            "/api/settings",
            json={"settings": {"bt.extra_trackers": bad}},
            headers=_signed("PUT", "/api/settings"),
        )
        assert bad_response.status_code == 400, bad_response.text


def _signed(method: str, path: str) -> dict[str, str]:
    from tests.conftest import sign_headers

    return sign_headers(method=method, path=path)


def test_settings_service_falls_back_when_tracker_keys_missing(tmp_path: Any) -> None:
    from app.config import Settings
    from app.db import connect, initialize_database, write_settings

    settings = Settings(
        data_root=tmp_path / "data",
        gateway_secret="x" * 32,
        gateway_max_skew_sec=60,
        public_base_url="https://box.adep.top",
    )
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "DELETE FROM settings WHERE key IN ('bt.extra_trackers','bt.auto_public_trackers')"
        )
    finally:
        conn.close()
    service = SettingsService(settings, engine=None)  # type: ignore[arg-type]
    values = service.get_settings()
    assert values["bt.extra_trackers"] == DEFAULT_PUBLIC_TRACKERS
    assert values["bt.auto_public_trackers"] is True