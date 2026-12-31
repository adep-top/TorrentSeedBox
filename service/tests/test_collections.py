from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.catalog import CatalogFetchError
from app.collections import (
    collection_cache_rel,
    derive_language_fields,
    is_port_game,
    parse_collection_entries,
)
from app.config import Settings
from tests.conftest import app_for, sign_headers


def _btih(number: int) -> str:
    return f"{number:040x}"


def _entry(topic_id: str, title: str, number: int, **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "title": title,
        "size": extra.pop("size", "1.00 GB"),
        "magnet": f"magnet:?xt=urn:btih:{_btih(number)}&dn=demo",
        "topic_id": topic_id,
        "url": f"https://example.test/topic/{topic_id}",
        "genre": extra.pop("genre", "Action"),
        "developer": "Dev",
        "description": f"desc {topic_id}",
        "cover": f"https://example.test/cover/{topic_id}.jpg",
        "screenshots": [],
    }
    data.update(extra)
    return data


def _get(client: TestClient, path: str):
    return client.get(path, headers=sign_headers(path=path))


def _post(client: TestClient, path: str):
    return client.post(path, headers=sign_headers(method="POST", path=path))


def _write_collection(settings: Settings, collection_id: str, entries: list[Any]) -> Path:
    path = settings.data_root / collection_cache_rel(collection_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    return path


def _seed_catalog(client: TestClient, settings: Settings) -> None:
    entries = [
        _entry(
            "2001",
            "塞尔达传说 旷野之息 [NSZ][ENG]",
            number=1,
            genre="Action",
            size="3.29 GB",
            year="2017, 3月",
            languages="zh-Hans,en,ru,ja",
            interface_lang="英语 [ENG]",
            title_id="010000000001000",
        ),
        _entry(
            "2002",
            "Dome Keeper [NSP]",
            number=2,
            genre="Tower Defense",
            size="603.4 MB",
            year="2022, 9月",
            languages="en",
            interface_lang="英语 [ENG]",
            title_id="0100AAAA00000000",
        ),
        _entry(
            "2003",
            "Hollow Knight [NRO]",
            number=3,
            genre="Homebrew",
            size="2.00 GB",
            year="2018, 6月",
            languages="en",
            image_format="NRO",
        ),
        _entry(
            "2004",
            "Port Master Demo",
            number=4,
            genre="Action",
            size="500 MB",
            year="",
            image_format="NRO",
        ),
        _entry(
            "2005",
            "普通角色扮演游戏",
            number=5,
            genre="RPG",
            size="4.00 GB",
            year="2024, 1月",
            languages="zh-Hant,zh-Hans",
            interface_lang="中文",
        ),
    ]
    local_path = settings.data_root / "local" / "main.json"
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    created = client.post(
        "/api/catalog/sources",
        json={"name": "Main", "type": "local_file", "url": "local/main.json", "priority": 10},
        headers=sign_headers(method="POST", path="/api/catalog/sources"),
    )
    assert created.status_code == 201, created.text
    sync = _post(client, "/api/catalog/sync")
    assert sync.status_code == 200, sync.text


def _seed_collections(client: TestClient, settings: Settings) -> None:
    _write_collection(
        settings,
        "top_100",
        [
            {"title": "Dome Keeper", "title_id": "0100aaaa00000000", "metacritic": 88},
            {"title": "塞尔达传说：旷野之息", "metacritic": 97},
            {"title": "Not In Catalog", "metacritic": 99},
        ],
    )
    _write_collection(
        settings,
        "action_adventure",
        [{"title": "Dome Keeper"}, {"title": "Port Master Demo"}],
    )
    _write_collection(settings, "new_release", [{"title": "普通角色扮演游戏"}])
    app = app_for(client)
    app.state.catalog.rebuild_collections()


def test_collections_endpoint_counts_sorting_and_filters(client: TestClient, settings: Settings) -> None:
    _seed_catalog(client, settings)
    _seed_collections(client, settings)

    collections = _get(client, "/api/catalog/collections")
    assert collections.status_code == 200, collections.text
    body = collections.json()
    items = {item["id"]: item for item in body["items"]}
    assert items["all_games"]["count"] == 5
    assert items["all_games"]["rated_count"] == 2
    assert items["top_100"]["count"] == 2
    assert items["top_100"]["top_score"] == 97
    assert items["top_100"]["group"] == "main"
    assert items["action_adventure"]["count"] == 2
    assert items["ports_homebrew"]["count"] == 2
    assert items["new_release"]["count"] == 1
    assert "favorites" in items

    curated = _get(client, "/api/catalog/games?collection=top_100")
    assert curated.status_code == 200, curated.text
    cached = curated.json()
    assert [item["title"] for item in cached["items"]] == ["Dome Keeper [NSP]", "塞尔达传说 旷野之息 [NSZ][ENG]"]
    assert cached["sort"] == "curated"
    first = cached["items"][0]
    assert first["metacritic"] == 88
    assert set(first["collections"]) == {"action_adventure", "top_100"}
    assert first["lang_codes"] == ["en"]
    assert first["lang_primary"] == "en"
    zelda = cached["items"][1]
    assert zelda["metacritic"] == 97
    assert set(zelda["lang_codes"]) == {"zh", "en", "ru", "ja"}

    rating = _get(client, "/api/catalog/games?sort=rating_desc").json()
    assert [item["title"] for item in rating["items"][:2]] == [
        "塞尔达传说 旷野之息 [NSZ][ENG]",
        "Dome Keeper [NSP]",
    ]
    assert all(item["metacritic"] is None for item in rating["items"][2:])

    hot = _get(client, "/api/catalog/games?sort=hot").json()
    # Dome Keeper 入选 2 个合集且有评分，热度高于只入选 Top100 的塞尔达
    assert hot["items"][0]["title"] == "Dome Keeper [NSP]"

    ports = _get(client, "/api/catalog/games?collection=ports_homebrew").json()
    assert {item["title"] for item in ports["items"]} == {"Hollow Knight [NRO]", "Port Master Demo"}
    assert all(item["is_port"] for item in ports["items"])

    chinese = _get(client, "/api/catalog/games?language=zh").json()
    assert {item["title"] for item in chinese["items"]} == {
        "塞尔达传说 旷野之息 [NSZ][ENG]",
        "普通角色扮演游戏",
    }

    rated_only = _get(client, "/api/catalog/games?rated=true").json()
    assert rated_only["total"] == 2

    years = _get(client, "/api/catalog/games?sort=year_desc").json()
    assert years["items"][0]["title"] == "普通角色扮演游戏"
    assert years["items"][-1]["title"] == "Port Master Demo"

    ids = _get(client, f"/api/catalog/games?ids={hot['items'][0]['id']},{hot['items'][1]['id']}").json()
    assert ids["total"] == 2

    assert _get(client, "/api/catalog/games?collection=nope").status_code == 400
    assert _get(client, "/api/catalog/games?sort=nope").status_code == 400
    assert _get(client, "/api/catalog/games?language=xx").status_code == 400
    assert _get(client, "/api/catalog/games?sort=curated").status_code == 400
    assert _get(client, "/api/catalog/games?ids=abc").status_code == 400


def test_refresh_endpoint_fetches_and_falls_back_to_cache(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_catalog(client, settings)
    _write_collection(settings, "top_100", [{"title": "Dome Keeper", "metacritic": 90}])
    app = app_for(client)
    service = app.state.catalog

    def fake_fetch(self: Any, url: str) -> list[dict[str, Any]]:
        if url.endswith("/top_100.json"):
            return [{"title": "Dome Keeper", "title_id": "", "metacritic": 91}]
        raise CatalogFetchError("boom")

    monkeypatch.setattr(type(service), "_fetch_collection_entries", fake_fetch)
    response = _post(client, "/api/catalog/collections/refresh")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["summary"]["ok"] is False
    results = {item["id"]: item for item in body["summary"]["results"]}
    assert results["top_100"]["ok"] is True
    assert results["top_100"]["entries"] == 1
    assert results["arcade"]["ok"] is False
    assert "boom" in (results["arcade"]["error"] or "")
    items = {item["id"]: item for item in body["collections"]["items"]}
    assert items["top_100"]["count"] == 1
    assert body["collections"]["meta"]["last_error"] is not None
    games = _get(client, "/api/catalog/games?collection=top_100").json()["items"]
    assert games[0]["title"] == "Dome Keeper [NSP]"
    assert games[0]["metacritic"] == 91


def test_port_and_language_helpers() -> None:
    assert is_port_game("Hollow Knight [NRO]", "NRO", "Homebrew", "") is True
    assert is_port_game("Hollow Knight [NRO]", "NRO", "Metroidvania", "") is False
    assert is_port_game("Game (移植版)", "NRO", "", "") is True
    assert is_port_game("Some Game", "NSP", "", "5799905") is True
    assert is_port_game("Game Port Edition", "NRO", "", "") is True
    assert is_port_game("Game Port Edition", "NSP", "", "") is False
    assert is_port_game("FIFA", "NSP", "Sports", "") is False
    assert is_port_game("Zelda", "NSZ", "Action", "") is False

    assert derive_language_fields({"languages": "zh-Hans,zh-Hant,en,ru"}, "英语 [ENG]") == (
        "zh,en,ru",
        "en",
    )
    assert derive_language_fields({"languages": ""}, "中文") == ("zh", "zh")
    assert derive_language_fields({}, "") == ("", "")

    entries = parse_collection_entries(
        json.dumps([{"title": "A", "title_id": "0100", "metacritic": 88}, {"title": ""}, "bad"]).encode()
    )
    assert entries == [{"title": "A", "title_id": "0100", "metacritic": 88.0}]
    with pytest.raises(ValueError):
        parse_collection_entries(b'{"not": "list"}')