from __future__ import annotations

import json
from typing import Any

import urllib.parse

from fastapi.testclient import TestClient

from app.config import Settings
from app.search import (
    bounded_osa_distance,
    normalize_base_title,
    normalize_search_text,
    score_similar_text,
)
from tests.conftest import sign_headers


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
        "developer": extra.pop("developer", "Dev"),
        "description": f"desc {topic_id}",
        "cover": f"https://example.test/cover/{topic_id}.jpg",
        "screenshots": [],
    }
    data.update(extra)
    return data


def _get(client: TestClient, path: str):
    return client.get(path, headers=sign_headers(path=path))


def _seed(client: TestClient, settings: Settings, entries: list[dict[str, Any]]) -> None:
    local_path = settings.data_root / "local" / "search.json"
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    created = client.post(
        "/api/catalog/sources",
        json={"name": "Search", "type": "local_file", "url": "local/search.json", "priority": 10},
        headers=sign_headers(method="POST", path="/api/catalog/sources"),
    )
    assert created.status_code == 201, created.text
    synced = client.post("/api/catalog/sync", headers=sign_headers(method="POST", path="/api/catalog/sync"))
    assert synced.status_code == 200, synced.text


def _seed_games(client: TestClient, settings: Settings) -> None:
    entries = [
        _entry(
            "3001",
            "Hollow Knight [NRO]",
            101,
            genre="Metroidvania",
            developer="Team Cherry",
            languages="en,zh",
            year="2018",
        ),
        _entry(
            "3002",
            "Hollow Knight [NSP] [RUS]",
            102,
            genre="Metroidvania",
            developer="Team Cherry",
            languages="ru,en",
            year="2018",
        ),
        _entry(
            "3003",
            "Deadly Premonition Origins",
            103,
            genre="Adventure",
            developer="Toybox",
            languages="en",
            year="2019",
        ),
        _entry(
            "3004",
            "The Legend of Zelda: Link's Awakening",
            104,
            genre="Adventure",
            developer="Grezzo",
            languages="en,zh",
            year="2019",
        ),
        _entry(
            "3005",
            "Super Mario Kart 8 Deluxe",
            105,
            genre="Racing",
            developer="Nintendo",
            languages="en,zh",
            year="2017",
        ),
        _entry(
            "3006",
            "Ёжик в тумане",
            106,
            genre="Adventure",
            developer="Indie",
            languages="ru",
            year="2020",
        ),
    ]
    _seed(client, settings, entries)


def test_search_normalization_and_typo_matching() -> None:
    assert normalize_search_text("  Ёжик [RUS]  Link's  II  ") == "ежик links 2"
    assert normalize_search_text("Pokémon") == "pokemon"
    assert normalize_base_title("Hollow Knight [NSP] [RUS]") == "hollow knight"
    assert normalize_base_title("Deadly Premonition (USA)") == "deadly premonition"
    assert bounded_osa_distance("hollowknght", "hollowknight", 2) == 1
    assert score_similar_text(normalize_search_text("dedly premonition"), normalize_search_text("Deadly Premonition")) is not None
    assert score_similar_text(normalize_search_text("mario kart"), normalize_search_text("Super Mario Kart 8 Deluxe")) is not None
    # 短查询不应在相似匹配中产生子串噪声
    assert score_similar_text(normalize_search_text("ys"), normalize_search_text("Xenoblade Chronicles")) is None
    assert score_similar_text(normalize_search_text("zelda"), normalize_search_text("Zelda II")) is not None


def test_two_tier_search_exact_and_similar(client: TestClient, settings: Settings) -> None:
    _seed_games(client, settings)

    # 拼写错误：无精确结果，但返回相似匹配
    typo_path = "/api/catalog/games?q=hollowknght&page=1&page_size=24"
    response = _get(client, typo_path)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total"] == 0
    assert data["items"] == []
    similar_titles = [item["title_clean"] for item in data["similar_items"]]
    assert any("Hollow Knight" in title for title in similar_titles), data["similar_items"]
    assert each_has_score(data["similar_items"])

    # 多词部分匹配 + 错字
    path = "/api/catalog/games?q=dedly+premonition"
    data = _get(client, path).json()
    assert data["total"] == 0
    assert any("Deadly Premonition" in item["title_clean"] for item in data["similar_items"])

    # 精确匹配存在时，相似结果排除精确命中项
    exact_path = "/api/catalog/games?q=Hollow&language=en"
    data = _get(client, exact_path).json()
    assert data["total"] >= 1
    exact_ids = {item["id"] for item in data["items"]}
    assert exact_ids.isdisjoint({item["id"] for item in data["similar_items"]})

    # 相似匹配同样遵守筛选条件
    filtered = _get(client, "/api/catalog/games?q=dedly&language=ja").json()
    assert filtered["total"] == 0
    assert filtered["similar_items"] == []

    # 规范化符号（ё → е、罗马数字）
    ru_path = "/api/catalog/games?q=" + urllib.parse.quote("ёжик")
    ru = _get(client, ru_path).json()
    assert ru["total"] == 1
    assert ru["items"][0]["topic_id"] == "3006"
    # ё → е 规范化后进入相似匹配
    normalized_ru = _get(client, "/api/catalog/games?q=" + urllib.parse.quote("ежик")).json()
    assert any(item["topic_id"] == "3006" for item in normalized_ru["similar_items"])

    # 第二页不重复计算相似区
    page2 = _get(client, "/api/catalog/games?q=Hollow&page=2&page_size=1").json()
    assert page2["similar_items"] == []


def each_has_score(items: list[dict[str, Any]]) -> bool:
    return all(isinstance(item.get("search_score"), (int, float)) for item in items)


def test_game_detail_versions_and_related(client: TestClient, settings: Settings) -> None:
    _seed_games(client, settings)
    listing = _get(client, "/api/catalog/games?q=Hollow&page_size=50").json()
    items = [item for item in listing["items"] if item["title"].startswith("Hollow Knight")]
    assert len(items) >= 2
    nro = next(item for item in items if "[NRO]" in item["title"])
    nsp = next(item for item in items if "[NSP]" in item["title"])
    detail = _get(client, f"/api/catalog/games/{nro['id']}").json()["game"]
    version_ids = [entry["id"] for entry in detail["versions"]]
    assert nsp["id"] in version_ids
    assert all(entry["relation"] in ("其他版本", "同 Title ID") for entry in detail["versions"])
    # 其他作品的同开发商/同合集进入相关推荐，且不与版本重复
    related_ids = {entry["id"] for entry in detail["related"]}
    assert not (related_ids & set(version_ids))
    assert all(entry["relation"] in ("同开发商", "同合集") for entry in detail["related"])
