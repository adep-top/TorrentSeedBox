"""访客匿名只读游戏目录：免登录可浏览/搜索/详情/合集/图片代理与复制磁力，管理能力仍需网关签名。"""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from tests.conftest import sign_headers

_TASK_FIELDS = {"has_task", "task_id", "task_state"}


def _seed_catalog(client: TestClient, settings: Settings) -> list[int]:
    local = settings.data_root / "local"
    local.mkdir(parents=True, exist_ok=True)
    entries = [
        {
            "title": "Public Game One",
            "size": "1.00 GB",
            "magnet": "magnet:?xt=urn:btih:" + "1" * 40 + "&dn=one",
            "topic_id": "t1",
            "genre": "Action",
            "cover": "https://example.test/cover/1.jpg",
        },
        {
            "title": "Public Game Two",
            "size": "2.00 GB",
            "magnet": "magnet:?xt=urn:btih:" + "2" * 40 + "&dn=two",
            "topic_id": "t2",
            "genre": "RPG",
            "cover": "https://example.test/cover/2.jpg",
        },
    ]
    (local / "public.json").write_text(json.dumps(entries), encoding="utf-8")
    created = client.post(
        "/api/catalog/sources",
        json={
            "name": "Local Public",
            "type": "local_file",
            "url": "local/public.json",
            "lang": "zh_hans",
            "priority": 10,
        },
        headers=sign_headers(method="POST", path="/api/catalog/sources"),
    )
    assert created.status_code == 201, created.text
    source_id = created.json()["source"]["id"]
    synced = client.post(
        f"/api/catalog/sources/{source_id}/sync",
        headers=sign_headers(method="POST", path=f"/api/catalog/sources/{source_id}/sync"),
    )
    assert synced.status_code == 200, synced.text
    listed = client.get("/api/catalog/games?page=1&page_size=10", headers=sign_headers(path="/api/catalog/games?page=1&page_size=10"))
    assert listed.status_code == 200, listed.text
    return [int(item["id"]) for item in listed.json()["items"]]


def _strip_ok(view: dict[str, Any]) -> None:
    assert not (_TASK_FIELDS & set(view.keys())), view


def test_anonymous_catalog_read_is_public_and_task_fields_are_hidden(
    client: TestClient, settings: Settings
) -> None:
    game_ids = _seed_catalog(client, settings)
    assert len(game_ids) == 2

    # 已登录用户创建任务，目录条目进入「已入库」状态
    task_created = client.post(
        "/api/tasks",
        json={"game_id": game_ids[0]},
        headers=sign_headers(method="POST", path="/api/tasks"),
    )
    assert task_created.status_code in (200, 201), task_created.text

    # 匿名列表：字段裁剪 + has_task 筛选被忽略（不能推断任务列表）
    listing = client.get("/api/catalog/games?page=1&page_size=10")
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert body["total"] == 2
    assert all(item["magnet"].startswith("magnet:?xt=urn:btih:") for item in body["items"])
    for item in body["items"]:
        _strip_ok(item)
    filtered = client.get("/api/catalog/games?page=1&page_size=10&has_task=true")
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 2

    # 匿名详情：可拿到磁力与推荐，但 task 为 null 且不暴露任务归属字段
    detail = client.get(f"/api/catalog/games/{game_ids[0]}")
    assert detail.status_code == 200, detail.text
    detail_body = detail.json()
    assert detail_body["task"] is None
    assert detail_body["game"]["magnet"].startswith("magnet:?xt=urn:btih:")
    _strip_ok(detail_body["game"])
    for item in detail_body["game"].get("versions") or []:
        _strip_ok(item)
    for item in detail_body["game"].get("related") or []:
        _strip_ok(item)

    # 匿名合集与图片代理（缺参数返回 400 而非 401，证明已通过鉴权）
    collections = client.get("/api/catalog/collections")
    assert collections.status_code == 200
    assert any(item["id"] == "all_games" for item in collections.json()["items"])
    media = client.get("/api/media/image")
    assert media.status_code == 400
    assert media.json()["error"]["code"] == "TSB_MEDIA_INVALID_URL"

    # 登录用户访问同一公开目录接口：仍返回完整任务字段与任务对象
    signed_list_path = "/api/catalog/games?page=1&page_size=10"
    signed_list = client.get(signed_list_path, headers=sign_headers(path=signed_list_path))
    assert signed_list.status_code == 200
    signed_items = {int(item["id"]): item for item in signed_list.json()["items"]}
    assert signed_items[game_ids[0]]["has_task"] is True
    assert signed_items[game_ids[0]]["task_id"] == task_created.json()["task"]["id"]

    signed_detail_path = f"/api/catalog/games/{game_ids[0]}"
    signed_detail = client.get(
        signed_detail_path, headers=sign_headers(path=signed_detail_path)
    )
    assert signed_detail.status_code == 200
    assert signed_detail.json()["task"]["id"] == task_created.json()["task"]["id"]
    assert signed_detail.json()["game"]["has_task"] is True


def test_public_catalog_route_rejects_tampered_signature(client: TestClient) -> None:
    path = "/api/catalog/games"
    headers = {**sign_headers(path=path), "X-Adep-Signature": "deadbeef"}
    response = client.get(path, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TSB_AUTH_BAD_SIGNATURE"

    # 仅带部分身份头也按签名校验（不能靠残缺头绕过）
    partial = client.get(path, headers={"X-Adep-User-Id": "attacker"})
    assert partial.status_code == 401
    assert partial.json()["error"]["code"] == "TSB_AUTH_MISSING"


def test_anonymous_admin_and_write_endpoints_still_require_auth(client: TestClient) -> None:
    protected_gets = [
        "/api/me",
        "/api/tasks",
        "/api/shares",
        "/api/settings",
        "/api/catalog/sources",
        "/api/publish",
        "/api/system/stats",
        "/api/system/alerts",
        "/api/system/media-health",
        "/api/health-panel",
        "/api/does-not-exist",
    ]
    for path in protected_gets:
        response = client.get(path)
        assert response.status_code == 401, path
        assert response.json()["error"]["code"].startswith("TSB_AUTH_")

    protected_writes = [
        ("POST", "/api/tasks"),
        ("POST", "/api/tasks/import"),
        ("POST", "/api/catalog/collections/refresh"),
        ("POST", "/api/catalog/games"),
        ("POST", "/api/catalog/games/1"),
        ("POST", "/api/catalog/sources"),
        ("PUT", "/api/settings"),
        ("PUT", "/api/catalog/sources/1"),
        ("DELETE", "/api/tasks/1"),
        ("DELETE", "/api/shares/1"),
        ("POST", "/api/publish/rebuild"),
        ("POST", "/api/publish/access-token/rotate"),
    ]
    for method, path in protected_writes:
        response = client.request(method, path, json={})
        assert response.status_code == 401, f"{method} {path}"
        assert response.json()["error"]["code"].startswith("TSB_AUTH_")

    # 非数字 game_id 不在公开白名单内，同样要求登录
    bad_id = client.get("/api/catalog/games/abc")
    assert bad_id.status_code == 401