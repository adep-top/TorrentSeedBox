from __future__ import annotations

import base64
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from tests.conftest import app_for, delete_confirmed, sign_headers


def _btih(number: int) -> str:
    return f"{number:040x}"


def _entry(
    topic_id: str,
    title: str,
    btih: str | None,
    *,
    size: str = "1.00 GB",
    **extra: Any,
) -> dict[str, Any]:
    magnet = f"magnet:?xt=urn:btih:{btih}&dn=demo" if btih is not None else ""
    data: dict[str, Any] = {
        "title": title,
        "size": size,
        "magnet": magnet,
        "topic_id": topic_id,
        "url": f"https://example.test/topic/{topic_id}",
        "genre": extra.pop("genre", "Action"),
        "developer": extra.pop("developer", "Dev"),
        "description": extra.pop("description", f"desc {topic_id}"),
        "cover": f"https://example.test/cover/{topic_id}.jpg",
        "screenshots": [f"https://example.test/shot/{topic_id}.jpg"],
    }
    data.update(extra)
    return data


def _write_catalog(settings: Settings, relative: str, entries: list[Any]) -> Path:
    path = settings.data_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    return path


def _create_source(
    client: TestClient,
    *,
    name: str,
    url: str,
    priority: int = 100,
    source_type: str = "local_file",
    **extra: Any,
) -> dict[str, Any]:
    payload = {"name": name, "type": source_type, "url": url, "priority": priority, **extra}
    response = client.post(
        "/api/catalog/sources",
        json=payload,
        headers=sign_headers(method="POST", path="/api/catalog/sources"),
    )
    assert response.status_code == 201, response.text
    return response.json()["source"]


def _get(client: TestClient, path: str, **kwargs: Any):
    return client.get(path, headers=sign_headers(path=path), **kwargs)


def _post(client: TestClient, path: str, body: dict[str, Any] | None = None):
    headers = sign_headers(method="POST", path=path)
    if body is None:
        return client.post(path, headers=headers)
    return client.post(path, json=body, headers=headers)


def _put(client: TestClient, path: str, body: dict[str, Any]):
    return client.put(path, json=body, headers=sign_headers(method="PUT", path=path))


def _delete(client: TestClient, path: str):
    return delete_confirmed(client, path, sign_headers(method="DELETE", path=path))


def test_catalog_sources_crud_and_validation(client: TestClient, settings: Settings) -> None:
    local = settings.data_root / "local"
    local.mkdir(parents=True, exist_ok=True)
    (local / "cat.json").write_text("[]", encoding="utf-8")

    created = _post(
        client,
        "/api/catalog/sources",
        {
            "name": "Local Main",
            "type": "local_file",
            "url": "local/cat.json",
            "lang": "zh_hans",
            "priority": 10,
        },
    )
    assert created.status_code == 201
    source = created.json()["source"]
    assert source["name"] == "Local Main"
    assert source["type"] == "local_file"
    assert source["mirrors"] == []
    assert source["enabled"] is True
    assert source["last_status"] == "never"
    assert source["last_count"] == 0
    source_id = source["id"]

    # 校验失败分支
    bad_type = _post(
        client,
        "/api/catalog/sources",
        {"name": "Bad", "type": "ftp", "url": "local/cat.json"},
    )
    assert bad_type.status_code == 400
    traversal = _post(
        client,
        "/api/catalog/sources",
        {"name": "Bad", "type": "local_file", "url": "../../etc/passwd"},
    )
    assert traversal.status_code == 400
    bad_url = _post(
        client,
        "/api/catalog/sources",
        {"name": "Bad", "type": "json_url", "url": "ftp://example.test/cat.json"},
    )
    assert bad_url.status_code == 400
    bad_lang = _post(
        client,
        "/api/catalog/sources",
        {"name": "Bad", "type": "local_file", "url": "local/cat.json", "lang": "bad-lang"},
    )
    assert bad_lang.status_code == 400
    bad_priority = _post(
        client,
        "/api/catalog/sources",
        {
            "name": "Bad",
            "type": "local_file",
            "url": "local/cat.json",
            "priority": "high",
        },
    )
    assert bad_priority.status_code == 400
    bad_mirror = _post(
        client,
        "/api/catalog/sources",
        {
            "name": "Bad",
            "type": "local_file",
            "url": "local/cat.json",
            "mirrors": ["../../etc/shadow"],
        },
    )
    assert bad_mirror.status_code == 400
    missing_required = _post(client, "/api/catalog/sources", {"name": "Only Name"})
    assert missing_required.status_code == 400

    # 敏感请求头返回时掩码；PUT 回传掩码保留旧值
    secret_source = _post(
        client,
        "/api/catalog/sources",
        {
            "name": "Header Source",
            "type": "json_url",
            "url": "https://example.test/catalog.json",
            "headers": {"Authorization": "Bearer super-secret", "X-Plain": "yes"},
        },
    )
    assert secret_source.status_code == 201
    secret = secret_source.json()["source"]
    assert secret["headers"]["Authorization"] == "***"
    assert secret["headers"]["X-Plain"] == "yes"
    kept = _put(
        client,
        f"/api/catalog/sources/{secret['id']}",
        {"headers": {"Authorization": "***", "X-Plain": "updated"}},
    )
    assert kept.status_code == 200
    assert kept.json()["source"]["headers"]["X-Plain"] == "updated"
    app = app_for(client)
    row = app.state.catalog.get_source_row(secret["id"])
    stored_headers = json.loads(row["headers_json"])
    assert stored_headers["Authorization"] == "Bearer super-secret"

    listed = _get(client, "/api/catalog/sources")
    assert listed.status_code == 200
    names = [item["name"] for item in listed.json()["items"]]
    assert names == ["Local Main", "Header Source"]

    updated = _put(
        client, f"/api/catalog/sources/{source_id}", {"name": "Renamed", "priority": 5, "enabled": False}
    )
    assert updated.status_code == 200
    updated_source = updated.json()["source"]
    assert updated_source["name"] == "Renamed"
    assert updated_source["priority"] == 5
    assert updated_source["enabled"] is False
    assert "aggregate" in updated.json()

    deleted = _delete(client, f"/api/catalog/sources/{source_id}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert deleted.json()["source_id"] == source_id
    after = _get(client, "/api/catalog/sources").json()["items"]
    assert all(item["id"] != source_id for item in after)
    assert _delete(client, f"/api/catalog/sources/{source_id}").status_code == 404
    assert _put(client, f"/api/catalog/sources/{source_id}", {"name": "X"}).status_code == 404
    assert _post(client, f"/api/catalog/sources/{source_id}/test").status_code == 404


def test_sync_local_file_aggregates_search_and_publish(client: TestClient, settings: Settings) -> None:
    base32_hash = base64.b32encode(bytes(range(20))).decode("ascii")
    entries = [
        _entry(
            "1001",
            "塞尔达传说 旷野之息 [NSZ][ENG]",
            _btih(1),
            size="3.29 GB",
            genre="Action",
            developer="Nintendo",
            languages="中文",
            interface_lang="英语 [ENG]",
            title_id="010000000001000",
            extra_field="kept",
        ),
        _entry(
            "1002",
            "Dome Keeper [NSP]",
            _btih(2),
            size="603.4 MB",
            genre="Tower Defense",
            developer="Bippinbits",
        ),
        _entry(
            "1003",
            "Base32 Game",
            base32_hash,
            size="1.50 GB",
            genre="Puzzle",
            developer="Other Dev",
        ),
        _entry(
            "1004",
            "No Magnet Game",
            None,
            size="10 MB",
            genre="Action",
            developer="Nobody",
        ),
        {"title": "bad missing topic", "magnet": f"magnet:?xt=urn:btih:{_btih(9)}"},
        {"topic_id": "1005", "magnet": f"magnet:?xt=urn:btih:{_btih(8)}"},
        "not-an-object",
        _entry("1006", "RPG Game", _btih(7), genre="RPG", developer="RPG Dev"),
        _entry("1006", "Duplicate Topic Game", _btih(6), genre="RPG"),
    ]
    _write_catalog(settings, "local/main.json", entries)
    _create_source(client, name="Main", url="local/main.json", priority=10)

    sync = _post(client, "/api/catalog/sync")
    assert sync.status_code == 200
    body = sync.json()
    result = body["results"][0]
    assert result["ok"] is True
    assert result["status"] == "synced"
    assert result["count"] == 5
    assert result["bad_count"] == 3
    assert result["duplicate_count"] == 1
    assert result["invalid_magnet_count"] == 1
    assert result["http_status"] is None
    assert body["aggregate"]["changed"] is True
    assert body["aggregate"]["item_count"] == 5
    assert body["publish"]["changed"] is True

    listing = _get(client, "/api/catalog/games?page_size=2&page=1")
    assert listing.status_code == 200
    page = listing.json()
    assert page["total"] == 5
    assert page["page"] == 1
    assert page["page_size"] == 2
    assert page["total_pages"] == 3
    assert len(page["items"]) == 2
    assert page["items"][0]["title"].startswith("塞尔达传说")
    assert page["items"][0]["title_clean"] == "塞尔达传说 旷野之息"
    assert page["items"][0]["publishable"] is True
    assert page["items"][0]["languages"] == "中文"
    assert page["items"][0]["title_id"] == "010000000001000"
    assert page["items"][0]["size_bytes"] == int(3.29 * 1024**3)
    assert page["items"][0]["source_ids"] == [1]
    assert page["items"][0]["alt_topic_ids"] == []

    page3 = _get(client, "/api/catalog/games?page_size=2&page=3").json()
    assert len(page3["items"]) == 1

    # 中文子串搜索（FTS 前缀 + LIKE 回退）
    chinese = _get(
        client, "/api/catalog/games?q=" + urllib.parse.quote("塞尔达")
    ).json()
    assert chinese["total"] == 1
    assert chinese["items"][0]["exported_topic_id"] == "1001"

    # 英文 FTS 命中与词中 LIKE 回退
    fts_hit = _get(client, "/api/catalog/games?q=Keeper").json()
    assert fts_hit["total"] == 1
    assert fts_hit["items"][0]["exported_topic_id"] == "1002"
    like_hit = _get(client, "/api/catalog/games?q=eeper").json()
    assert like_hit["total"] == 1
    assert like_hit["items"][0]["exported_topic_id"] == "1002"
    no_hit = _get(
        client, "/api/catalog/games?q=" + urllib.parse.quote("不存在的游戏")
    ).json()
    assert no_hit["total"] == 0

    # base32 btih 已规范化为 40 位 hex
    all_items = _get(client, "/api/catalog/games?page_size=100").json()["items"]
    base32_item = next(item for item in all_items if item["exported_topic_id"] == "1003")
    assert base32_item["btih"] == bytes(range(20)).hex()
    no_magnet_item = next(item for item in all_items if item["exported_topic_id"] == "1004")
    assert no_magnet_item["btih"] is None
    assert no_magnet_item["publishable"] is False

    # 筛选：genre 大小写不敏感、lang、min/max size、sort
    action = _get(client, "/api/catalog/games?genre=action").json()
    assert action["total"] == 2
    assert {item["exported_topic_id"] for item in action["items"]} == {"1001", "1004"}
    rpg = _get(client, "/api/catalog/games?genre=RPG").json()
    assert rpg["total"] == 1
    assert rpg["items"][0]["exported_topic_id"] == "1006"
    lang_filter = _get(client, "/api/catalog/games?lang=zh_hans").json()
    assert lang_filter["total"] == 5
    lang_eng = _get(client, "/api/catalog/games?lang=ENG").json()
    assert lang_eng["total"] == 1
    assert lang_eng["items"][0]["exported_topic_id"] == "1001"
    min_size = _get(client, f"/api/catalog/games?min_size={1024**3}").json()
    assert min_size["total"] == 3
    max_size = _get(client, f"/api/catalog/games?max_size={2 * 1024**3}").json()
    assert max_size["total"] == 4
    both = _get(client, f"/api/catalog/games?min_size={1024**3}&max_size={2 * 1024**3}").json()
    assert both["total"] == 2
    sorted_desc = _get(client, "/api/catalog/games?sort=size_desc&page_size=100").json()["items"]
    assert sorted_desc[0]["exported_topic_id"] == "1001"
    assert sorted_desc[-1]["exported_topic_id"] == "1004"
    sorted_asc = _get(client, "/api/catalog/games?sort=size_asc").json()["items"]
    assert sorted_asc[0]["exported_topic_id"] == "1004"
    clamped = _get(client, "/api/catalog/games?page_size=500").json()
    assert clamped["page_size"] == 100
    assert _get(client, "/api/catalog/games?sort=bogus").status_code == 400
    assert _get(client, "/api/catalog/games?page=0").status_code == 400
    assert _get(client, "/api/catalog/games?has_task=maybe").status_code == 400
    assert _get(client, "/api/catalog/games?min_size=abc").status_code == 400

    # 详情 + 关联任务
    detail = _get(client, "/api/catalog/games/1")
    assert detail.status_code == 200
    game = detail.json()["game"]
    assert game["exported_topic_id"] == "1001"
    assert game["screenshots"] == ["https://example.test/shot/1001.jpg"]
    assert game["task_id"] is None
    assert detail.json()["task"] is None
    assert _get(client, "/api/catalog/games/9999").status_code == 404

    magnet = f"magnet:?xt=urn:btih:{_btih(1)}&dn=demo"
    created_task = _post(client, "/api/tasks", {"magnet": magnet, "title": "Zelda"})
    assert created_task.status_code in (200, 201)
    has_task = _get(client, "/api/catalog/games?has_task=true").json()
    assert has_task["total"] == 1
    assert has_task["items"][0]["exported_topic_id"] == "1001"
    assert has_task["items"][0]["task_state"] is not None
    no_task = _get(client, "/api/catalog/games?has_task=false").json()
    assert no_task["total"] == 4
    detail_with_task = _get(client, "/api/catalog/games/1").json()
    assert detail_with_task["task"] is not None
    assert detail_with_task["game"]["has_task"] is True

    # 自动发布：仅可发布（合法 btih）条目，原样透传字段并替换 exported topic_id
    catalog_file = settings.exports_dir / "zh_hans" / "ZH_Hans_catalog.json"
    assert catalog_file.is_file()
    exported = json.loads(catalog_file.read_text(encoding="utf-8"))
    assert [item["topic_id"] for item in exported] == ["1001", "1002", "1003", "1006"]
    first = exported[0]
    assert first["title"] == "塞尔达传说 旷野之息 [NSZ][ENG]"
    assert first["languages"] == "中文"
    assert first["title_id"] == "010000000001000"
    assert first["extra_field"] == "kept"
    assert first["screenshots"] == ["https://example.test/shot/1001.jpg"]


def test_multi_source_dedup_priority_collision_and_isolation(
    client: TestClient, settings: Settings
) -> None:
    a_entries = [
        _entry("100", "Primary Title [NSZ]", _btih(1), size="2.00 GB", developer=""),
        _entry("500", "A Collision Game", _btih(3), genre="RPG"),
    ]
    b_entries = [
        _entry(
            "200",
            "Secondary Title",
            _btih(1),
            developer="Dev B",
            languages="中文",
            genre="Adventure",
        ),
        _entry("500", "B Collision Game", _btih(4), genre="RPG"),
        _entry("300", "B Only Game", _btih(5), genre="Puzzle"),
    ]
    _write_catalog(settings, "local/a.json", a_entries)
    _write_catalog(settings, "local/b.json", b_entries)
    source_a = _create_source(client, name="A", url="local/a.json", priority=10)
    source_b = _create_source(client, name="B", url="local/b.json", priority=20)
    source_bad = _create_source(client, name="Bad", url="local/missing.json", priority=5)

    sync = _post(client, "/api/catalog/sync")
    body = sync.json()
    assert body["ok"] is False
    by_id = {item["source_id"]: item for item in body["results"]}
    assert by_id[source_bad["id"]]["ok"] is False
    assert by_id[source_bad["id"]]["status"] == "error"
    assert "文件不存在" in by_id[source_bad["id"]]["error"]
    assert by_id[source_a["id"]]["ok"] is True
    assert by_id[source_b["id"]]["ok"] is True
    assert body["aggregate"]["item_count"] == 4
    assert body["aggregate"]["source_counts"][str(source_bad["id"])]["cached"] is False
    assert body["publish"] is not None

    sources = {item["id"]: item for item in _get(client, "/api/catalog/sources").json()["items"]}
    assert sources[source_bad["id"]]["last_status"] == "error"
    assert sources[source_bad["id"]]["last_error"]
    assert sources[source_a["id"]]["last_status"] == "ok"
    assert sources[source_a["id"]]["last_count"] == 2
    assert sources[source_b["id"]]["last_count"] == 3

    items = _get(client, "/api/catalog/games?page_size=100").json()["items"]
    assert len(items) == 4
    merged = next(item for item in items if item["title"] == "Primary Title [NSZ]")
    assert merged["developer"] == "Dev B"
    assert merged["languages"] == "中文"
    assert merged["genre"] == "Action"
    assert merged["source_ids"] == [source_a["id"], source_b["id"]]
    assert merged["alt_topic_ids"] == ["200"]
    assert merged["exported_topic_id"] == "100"
    assert merged["source_id"] == source_a["id"]

    a_collision = next(item for item in items if item["title"] == "A Collision Game")
    b_collision = next(item for item in items if item["title"] == "B Collision Game")
    assert a_collision["exported_topic_id"] == "500"
    assert b_collision["topic_id"] == "500"
    assert b_collision["exported_topic_id"] == f"src{source_b['id']}-500"
    b_only = next(item for item in items if item["title"] == "B Only Game")
    assert b_only["exported_topic_id"] == "300"

    exported = json.loads(
        (settings.exports_dir / "zh_hans" / "ZH_Hans_catalog.json").read_text(encoding="utf-8")
    )
    exported_ids = {item["topic_id"] for item in exported}
    assert exported_ids == {"100", "500", f"src{source_b['id']}-500", "300"}

    # 二次同步：A/B 命中本地 ETag 304；坏源仍失败；聚合未变化不触发发布
    second = _post(client, "/api/catalog/sync").json()
    second_by_id = {item["source_id"]: item for item in second["results"]}
    assert second_by_id[source_a["id"]]["status"] == "not_modified"
    assert second_by_id[source_a["id"]]["ok"] is True
    assert second_by_id[source_a["id"]]["count"] == 2
    assert second_by_id[source_b["id"]]["status"] == "not_modified"
    assert second["aggregate"]["changed"] is False
    assert second["publish"] is None

    # 禁用高优先级冲突源 B：聚合回退为 A，B 独有条目移除，碰撞前缀稳定释放
    updated = _put(
        client, f"/api/catalog/sources/{source_b['id']}", {"enabled": False}
    )
    assert updated.status_code == 200
    assert updated.json()["source"]["enabled"] is False
    assert updated.json()["aggregate"]["changed"] is True
    assert updated.json()["publish"] is not None
    remaining = _get(client, "/api/catalog/games?page_size=100").json()["items"]
    assert len(remaining) == 2
    merged_after = next(item for item in remaining if item["title"] == "Primary Title [NSZ]")
    assert merged_after["developer"] == ""
    assert merged_after["source_ids"] == [source_a["id"]]
    assert merged_after["alt_topic_ids"] == []
    assert {item["exported_topic_id"] for item in remaining} == {"100", "500"}

    # 删除源 B 后仍保持；删除后列表无 B
    deleted = _delete(client, f"/api/catalog/sources/{source_b['id']}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert len(_get(client, "/api/catalog/games").json()["items"]) == 2
    assert all(
        item["id"] != source_b["id"]
        for item in _get(client, "/api/catalog/sources").json()["items"]
    )


class _CatalogHandler(BaseHTTPRequestHandler):
    requests_log: list[dict[str, Any]] = []
    payload: list[dict[str, Any]] = []
    mirror_payload: list[dict[str, Any]] = []

    def do_GET(self) -> None:  # noqa: N802
        self.requests_log.append(
            {
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
            }
        )
        if self.path == "/broken.json":
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"boom")
            return
        if self.path == "/catalog.json":
            if self.headers.get("X-Test-Header") != "present":
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b"missing header")
                return
            etag = '"v1"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.end_headers()
                return
            body = json.dumps(self.payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("ETag", etag)
            self.send_header("Last-Modified", "Mon, 01 Jan 2024 00:00:00 GMT")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/mirror.json":
            body = json.dumps(self.mirror_payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("ETag", '"m1"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *_args: Any) -> None:
        return


def test_json_url_conditional_mirror_headers_and_test_endpoint(
    client: TestClient, settings: Settings
) -> None:
    _CatalogHandler.requests_log = []
    _CatalogHandler.payload = [
        _entry("2001", "HTTP Game One", _btih(21)),
        _entry("2002", "HTTP Game Two", _btih(22)),
    ]
    _CatalogHandler.mirror_payload = [_entry("3001", "Mirror Game", _btih(31))]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _CatalogHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        # 主地址失败 → 镜像故障转移
        mirror_source = _create_source(
            client,
            name="Mirror",
            url=f"{base}/broken.json",
            priority=20,
            source_type="json_url",
            mirrors=[f"{base}/mirror.json"],
        )
        # 需要自定义请求头的主地址源
        main_source = _create_source(
            client,
            name="HTTP Main",
            url=f"{base}/catalog.json",
            priority=10,
            source_type="json_url",
            headers={"X-Test-Header": "present"},
        )

        tested = _post(client, f"/api/catalog/sources/{main_source['id']}/test")
        assert tested.status_code == 200
        test_result = tested.json()["result"]
        assert test_result["ok"] is True
        assert test_result["count"] == 2
        assert test_result["bad_count"] == 0
        assert test_result["http_status"] == 200
        assert test_result["url_used"] == f"{base}/catalog.json"
        assert [item["topic_id"] for item in test_result["sample"]] == ["2001", "2002"]
        assert _get(client, "/api/catalog/games").json()["total"] == 0
        assert any(
            entry["headers"].get("x-test-header") == "present"
            for entry in _CatalogHandler.requests_log
        )

        first = _post(client, f"/api/catalog/sources/{main_source['id']}/sync")
        assert first.status_code == 200
        first_body = first.json()
        assert first_body["ok"] is True
        assert first_body["result"]["status"] == "synced"
        assert first_body["result"]["count"] == 2
        assert first_body["result"]["url_used"] == f"{base}/catalog.json"
        assert first_body["aggregate"]["item_count"] == 2
        assert first_body["source"]["etag"] == '"v1"'
        assert first_body["source"]["last_status"] == "ok"
        assert first_body["source"]["last_count"] == 2

        # 主地址 ETag 命中 304：保留数据不重写，聚合未变化
        second = _post(client, f"/api/catalog/sources/{main_source['id']}/sync").json()
        assert second["ok"] is True
        assert second["result"]["status"] == "not_modified"
        assert second["result"]["count"] == 2
        assert second["result"]["http_status"] == 304
        assert second["aggregate"]["changed"] is False
        assert second["publish"] is None
        assert any(
            entry["path"] == "/catalog.json"
            and entry["headers"].get("if-none-match") == '"v1"'
            for entry in _CatalogHandler.requests_log
        )

        # 镜像故障转移源同步成功
        mirror_sync = _post(client, f"/api/catalog/sources/{mirror_source['id']}/sync").json()
        assert mirror_sync["ok"] is True
        assert mirror_sync["result"]["status"] == "synced"
        assert mirror_sync["result"]["url_used"] == f"{base}/mirror.json"
        assert mirror_sync["result"]["count"] == 1
        assert mirror_sync["aggregate"]["item_count"] == 3
        assert mirror_sync["source"]["last_error"] is None
        assert mirror_sync["source"]["last_count"] == 1
        assert mirror_sync["publish"] is not None

        titles = {item["title"] for item in _get(client, "/api/catalog/games").json()["items"]}
        assert titles == {"HTTP Game One", "HTTP Game Two", "Mirror Game"}
    finally:
        server.shutdown()
        server.server_close()


def test_sync_source_specific_and_update_priority_change(
    client: TestClient, settings: Settings
) -> None:
    _write_catalog(settings, "local/one.json", [_entry("1", "One", _btih(1))])
    _write_catalog(settings, "local/two.json", [_entry("2", "Two", _btih(2))])
    one = _create_source(client, name="One", url="local/one.json", priority=10)
    two = _create_source(client, name="Two", url="local/two.json", priority=20)
    synced_one = _post(client, f"/api/catalog/sources/{one['id']}/sync").json()
    assert synced_one["ok"] is True
    assert synced_one["aggregate"]["item_count"] == 1
    assert [item["title"] for item in _get(client, "/api/catalog/games").json()["items"]] == ["One"]

    # 只同步指定源不影响其他源
    synced_two = _post(client, f"/api/catalog/sources/{two['id']}/sync").json()
    assert synced_two["ok"] is True
    assert synced_two["aggregate"]["item_count"] == 2
    assert _get(client, "/api/catalog/games").json()["total"] == 2

    # 修改优先级导致主记录变化 → 聚合/发布自动重建
    both = [
        _entry("10", "Title A", _btih(9), developer="Dev A"),
        _entry("20", "Title B", _btih(9), developer="Dev B"),
    ]
    _write_catalog(settings, "local/one.json", [both[0]])
    _write_catalog(settings, "local/two.json", [both[1]])
    _post(client, "/api/catalog/sync")
    merged = _get(client, "/api/catalog/games").json()["items"][0]
    assert merged["title"] == "Title A"
    assert merged["exported_topic_id"] == "10"
    changed = _put(client, f"/api/catalog/sources/{two['id']}", {"priority": 1})
    assert changed.status_code == 200
    assert changed.json()["aggregate"]["changed"] is True
    assert changed.json()["publish"] is not None
    merged_after = _get(client, "/api/catalog/games").json()["items"][0]
    assert merged_after["title"] == "Title B"
    # 同一 btih 跨优先级切换时沿用旧 exported_topic_id（10），保证客户端缓存稳定
    assert merged_after["exported_topic_id"] == "10"
