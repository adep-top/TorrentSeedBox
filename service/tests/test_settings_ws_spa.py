from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.engine import FakeTorrentEngine
from app.main import create_app
from tests.conftest import TEST_SECRET, delete_confirmed, sign_headers


def _btih(number: int) -> str:
    return f"{number:040x}"


def _magnet(number: int) -> str:
    return f"magnet:?xt=urn:btih:{_btih(number)}&dn=task-{number}"


def _get(client: TestClient, path: str, headers: dict[str, str] | None = None):
    merged = sign_headers(path=path)
    if headers:
        merged.update(headers)
    return client.get(path, headers=merged)


def _put(client: TestClient, path: str, body: dict[str, Any]):
    return client.put(path, json=body, headers=sign_headers(method="PUT", path=path))


def _post(client: TestClient, path: str, body: dict[str, Any] | None = None):
    headers = sign_headers(method="POST", path=path)
    if body is None:
        return client.post(path, headers=headers)
    return client.post(path, json=body, headers=headers)


def test_settings_get_update_validation_and_global_limits(
    client: TestClient, engine: FakeTorrentEngine
) -> None:
    assert client.get("/api/settings").status_code == 401

    initial = _get(client, "/api/settings")
    assert initial.status_code == 200
    settings = initial.json()["settings"]
    assert settings["bt.global_download_limit"] == 0
    assert settings["bt.global_upload_limit"] == 0
    assert settings["bt.min_free_space_gb"] == 50
    assert settings["bt.seed_after_download"] is True
    assert settings["bt.max_active_downloads"] == 3
    assert settings["catalog.sync_interval_hours"] == 12
    assert settings["share.default_expire_days"] == 0
    assert settings["share.global_download_limit"] == 0
    assert settings["share.max_concurrent_downloads"] == 0

    # 平铺 body 与 {"settings": ...} 两种形态都接受；限速热应用到引擎
    updated = _put(
        client,
        "/api/settings",
        {"bt.global_download_limit": 123456, "bt.global_upload_limit": 654321},
    )
    assert updated.status_code == 200
    assert updated.json()["settings"]["bt.global_download_limit"] == 123456
    assert updated.json()["settings"]["bt.global_upload_limit"] == 654321
    assert engine.global_download_limit == 123456
    assert engine.global_upload_limit == 654321

    nested = _put(
        client,
        "/api/settings",
        {"settings": {"bt.global_download_limit": 0, "bt.global_upload_limit": 1024}},
    )
    assert nested.status_code == 200
    assert engine.global_download_limit == 0
    assert engine.global_upload_limit == 1024
    persisted = _get(client, "/api/settings").json()["settings"]
    assert persisted["bt.global_upload_limit"] == 1024

    # 分享并发上限可读写（A3）
    conc = _put(client, "/api/settings", {"share.max_concurrent_downloads": 3})
    assert conc.status_code == 200
    assert conc.json()["settings"]["share.max_concurrent_downloads"] == 3
    assert _get(client, "/api/settings").json()["settings"]["share.max_concurrent_downloads"] == 3

    # 校验失败分支
    assert _put(client, "/api/settings", {}).status_code == 400
    assert _put(client, "/api/settings", {"settings": {}}).status_code == 400
    assert _put(client, "/api/settings", {"unknown.key": 1}).status_code == 400
    assert _put(client, "/api/settings", {"bt.global_download_limit": "fast"}).status_code == 400
    assert _put(client, "/api/settings", {"bt.global_download_limit": True}).status_code == 400
    assert _put(client, "/api/settings", {"bt.global_download_limit": -1}).status_code == 400
    assert _put(client, "/api/settings", {"bt.seed_after_download": 1}).status_code == 400
    assert _put(client, "/api/settings", {"catalog.sync_interval_hours": 0}).status_code == 400
    assert _put(client, "/api/settings", {"catalog.sync_interval_hours": 9999}).status_code == 400
    assert _put(client, "/api/settings", {"share.max_concurrent_downloads": -1}).status_code == 400
    assert _put(client, "/api/settings", {"share.max_concurrent_downloads": 1001}).status_code == 400
    assert _put(client, "/api/settings", {"bt.max_active_downloads": 1001}).status_code == 400


def test_settings_disk_threshold_active_limit_and_share_defaults(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    # 磁盘阈值：设置极大阈值后新任务 507；已存在任务去重仍允许
    assert _put(client, "/api/settings", {"bt.min_free_space_gb": 1000000}).status_code == 200
    blocked = _post(client, "/api/tasks", {"magnet": _magnet(1)})
    assert blocked.status_code == 507
    assert blocked.json()["error"]["code"] == "TSB_LOW_DISK_SPACE"
    assert _get(client, "/api/tasks").json()["items"] == []
    assert _put(client, "/api/settings", {"bt.min_free_space_gb": 50}).status_code == 200

    # seed_after_download=false 影响新任务默认做种开关
    assert _put(client, "/api/settings", {"bt.seed_after_download": False}).status_code == 200
    task_without_seed = _post(client, "/api/tasks", {"magnet": _magnet(2), "title": "No seed"})
    assert task_without_seed.status_code == 201
    assert task_without_seed.json()["task"]["seeding"] is False
    assert _put(client, "/api/settings", {"bt.seed_after_download": True}).status_code == 200

    # 并发下载上限：达到上限后新 btih 不再 409，而是入队等待（queued，引擎暂停）；
    # 重复 btih 仍返回 duplicate:true；调高上限后队列按顺序自动恢复
    assert _put(client, "/api/settings", {"bt.max_active_downloads": 1}).status_code == 200
    duplicate = _post(client, "/api/tasks", {"magnet": _magnet(2)})
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    queued_active = _post(client, "/api/tasks", {"magnet": _magnet(3)})
    assert queued_active.status_code == 201
    queued_task = queued_active.json()["task"]
    assert queued_task["state"] == "queued"
    assert queued_task["queue_position"] == 1
    assert queued_task["auto_paused"] is False
    assert queued_task["started_at"] is None
    snapshot3 = engine.status(_btih(3))
    assert snapshot3 is not None
    assert snapshot3.state == "paused"
    assert _put(client, "/api/settings", {"bt.max_active_downloads": 3}).status_code == 200
    items = {item["btih"]: item for item in _get(client, "/api/tasks").json()["items"]}
    assert items[_btih(3)]["state"] in ("fetching_metadata", "downloading")
    assert items[_btih(3)]["queue_position"] is None
    snapshot3 = engine.status(_btih(3))
    assert snapshot3 is not None
    assert snapshot3.state != "paused"

    # share.default_expire_days 作为未传 expires_in_days 时的默认有效期
    assert _put(client, "/api/settings", {"share.default_expire_days": 7}).status_code == 200
    task_id = task_without_seed.json()["task"]["id"]
    share_path = f"/api/tasks/{task_id}/share"
    created = client.post(share_path, json={}, headers=sign_headers(method="POST", path=share_path))
    assert created.status_code == 200
    expires_at = created.json()["expires_at"]
    now = int(time.time())
    assert expires_at is not None
    assert now + 6 * 86400 <= expires_at <= now + 8 * 86400
    assert _put(client, "/api/settings", {"share.default_expire_days": 0}).status_code == 200

    # 分享全局限速设置持久化并可用于下载流
    assert _put(client, "/api/settings", {"share.global_download_limit": 2048}).status_code == 200
    assert _get(client, "/api/settings").json()["settings"]["share.global_download_limit"] == 2048
    assert settings.db_path.is_file()


def test_max_active_seeds_limit_enforced_and_rebalanced(
    client: TestClient, engine: FakeTorrentEngine
) -> None:
    created: dict[str, int] = {}
    for number in (101, 102, 103):
        title = f"Seed {number}"
        response = _post(client, "/api/tasks", {"magnet": _magnet(number), "title": title})
        assert response.status_code == 201
        created[title] = response.json()["task"]["id"]
        engine.complete(_btih(number))

    # 上限 2：3 个任务完成进入做种，按加入顺序保留 Seed 101/102，较新的 Seed 103 自动暂停等待槽位
    assert _put(client, "/api/settings", {"bt.max_active_seeds": 2}).status_code == 200
    items = {item["title"]: item for item in _get(client, "/api/tasks").json()["items"]}
    assert items["Seed 101"]["state"] == "seeding"
    assert items["Seed 102"]["state"] == "seeding"
    assert items["Seed 103"]["state"] == "paused"
    assert items["Seed 103"]["auto_paused"] is True
    assert items["Seed 101"]["auto_paused"] is False
    snapshot103 = engine.status(_btih(103))
    assert snapshot103 is not None
    assert snapshot103.state == "paused"
    snapshot101 = engine.status(_btih(101))
    assert snapshot101 is not None
    assert snapshot101.state == "seeding"

    # 删除一个做种任务释放槽位 → 等待队列中的 Seed 103 自动恢复做种
    delete_path = f"/api/tasks/{created['Seed 101']}"
    deleted = delete_confirmed(client, delete_path, sign_headers(method="DELETE", path=delete_path))
    assert deleted.status_code == 200
    items = {item["title"]: item for item in _get(client, "/api/tasks").json()["items"]}
    assert "Seed 101" not in items
    assert items["Seed 102"]["state"] == "seeding"
    assert items["Seed 103"]["state"] == "seeding"
    assert items["Seed 103"]["auto_paused"] is False
    snapshot103 = engine.status(_btih(103))
    assert snapshot103 is not None
    assert snapshot103.state == "seeding"

    # 调低上限到 1：较新的 Seed 103 被自动暂停；手工恢复被 409 TSB_MAX_ACTIVE_SEEDS 拒绝
    assert _put(client, "/api/settings", {"bt.max_active_seeds": 1}).status_code == 200
    items = {item["title"]: item for item in _get(client, "/api/tasks").json()["items"]}
    assert items["Seed 102"]["state"] == "seeding"
    assert items["Seed 103"]["state"] == "paused"
    assert items["Seed 103"]["auto_paused"] is True

    resume_103 = f"/api/tasks/{created['Seed 103']}/resume"
    blocked = client.post(resume_103, headers=sign_headers(method="POST", path=resume_103))
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "TSB_MAX_ACTIVE_SEEDS"
    snapshot103 = engine.status(_btih(103))
    assert snapshot103 is not None
    assert snapshot103.state == "paused"

    # 上限 1 时暂停正在做种的 Seed 102 → 释放槽位自动恢复 Seed 103
    pause_102 = f"/api/tasks/{created['Seed 102']}/pause"
    paused = client.post(pause_102, headers=sign_headers(method="POST", path=pause_102))
    assert paused.status_code == 200
    assert paused.json()["task"]["state"] == "paused"
    assert paused.json()["task"]["auto_paused"] is False
    items = {item["title"]: item for item in _get(client, "/api/tasks").json()["items"]}
    assert items["Seed 102"]["state"] == "paused"
    assert items["Seed 102"]["auto_paused"] is False
    assert items["Seed 103"]["state"] == "seeding"
    assert items["Seed 103"]["auto_paused"] is False
    snapshot103 = engine.status(_btih(103))
    assert snapshot103 is not None
    assert snapshot103.state == "seeding"

    # 调高到 2 并恢复 Seed 102（不超限）；再设为 0 不限，所有等待任务恢复
    assert _put(client, "/api/settings", {"bt.max_active_seeds": 2}).status_code == 200
    resumed = client.post(pause_102.replace("/pause", "/resume"), headers=sign_headers(method="POST", path=pause_102.replace("/pause", "/resume")))
    assert resumed.status_code == 200
    assert resumed.json()["task"]["state"] == "seeding"
    items = {item["title"]: item for item in _get(client, "/api/tasks").json()["items"]}
    assert items["Seed 102"]["state"] == "seeding"
    assert items["Seed 103"]["state"] == "seeding"
    assert _put(client, "/api/settings", {"bt.max_active_seeds": 0}).status_code == 200


def test_websocket_snapshot_requires_signature_and_streams(client: TestClient) -> None:
    created = _post(client, "/api/tasks", {"magnet": _magnet(11), "title": "WS Task"})
    assert created.status_code == 201

    try:
        with client.websocket_connect("/api/ws") as websocket:
            websocket.receive_json()
    except Exception as exc:  # 未带网关签名应被拒绝（1008 / 403）
        assert "1008" in str(exc) or "403" in str(exc) or getattr(exc, "code", None) == 1008
    else:  # pragma: no cover
        raise AssertionError("未授权的 WebSocket 不应被接受")

    headers = sign_headers(method="GET", path="/api/ws")
    with client.websocket_connect("/api/ws", headers=headers) as websocket:
        first = websocket.receive_json()
        assert first["type"] == "snapshot"
        assert isinstance(first["ts"], int)
        assert first["system"]["engine_ready"] is True
        assert first["system"]["listen_port"] == 6881
        assert {task["title"] for task in first["tasks"]} == {"WS Task"}
        assert "catalog" in first
        assert "sources" in first["catalog"]
        assert "meta" in first["catalog"]
        second = websocket.receive_json()
        assert second["type"] == "snapshot"
        assert second["ts"] >= first["ts"]

    # query 也参与签名
    query_path = "/api/ws?probe=1"
    with client.websocket_connect(
        query_path, headers=sign_headers(method="GET", path=query_path)
    ) as websocket:
        assert websocket.receive_json()["type"] == "snapshot"
    try:
        with client.websocket_connect(
            query_path, headers=sign_headers(method="GET", path="/api/ws")
        ) as websocket:
            websocket.receive_json()
    except Exception as exc:
        assert "1008" in str(exc) or "403" in str(exc) or getattr(exc, "code", None) == 1008
    else:  # pragma: no cover
        raise AssertionError("query 签名不一致的 WebSocket 不应被接受")


def test_spa_static_assets_and_fallback(tmp_path: Path) -> None:
    static_dir = tmp_path / "static"
    assets_dir = static_dir / "assets"
    assets_dir.mkdir(parents=True)
    index_html = (
        '<!doctype html><html><head><meta charset="utf-8"><title>TSB SPA</title></head>'
        '<body><div id="app"></div><script type="module" src="/assets/app-abc123.js"></script></body></html>'
    )
    (static_dir / "index.html").write_text(index_html, encoding="utf-8")
    (assets_dir / "app-abc123.js").write_text('console.log("tsb-spa");', encoding="utf-8")
    (assets_dir / "app-abc123.css").write_text("body{color:#fff}", encoding="utf-8")
    (static_dir / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")

    settings = Settings(
        data_root=tmp_path / "spa-data",
        gateway_secret=TEST_SECRET,
        static_dir=static_dir,
    )
    engine = FakeTorrentEngine(settings)
    with TestClient(create_app(settings, engine=engine)) as spa_client:
        root = spa_client.get("/")
        assert root.status_code == 200
        assert root.headers["content-type"].startswith("text/html")
        assert root.headers["cache-control"] == "no-cache"
        assert 'id="app"' in root.text
        assert "/assets/app-abc123.js" in root.text
        for route in ("/games", "/tasks", "/shares", "/sources", "/publish", "/settings"):
            response = spa_client.get(route)
            assert response.status_code == 200, route
            assert 'id="app"' in response.text, route

        # /assets/* 匿名可读（Hub 公开白名单），带长缓存；JS/CSS MIME 正确
        script = spa_client.get("/assets/app-abc123.js")
        assert script.status_code == 200
        assert script.text == 'console.log("tsb-spa");'
        assert script.headers["content-type"].startswith("text/javascript")
        assert "immutable" in script.headers["cache-control"]
        style = spa_client.get("/assets/app-abc123.css")
        assert style.status_code == 200
        assert style.headers["content-type"].startswith("text/css")

        # HEAD：只回头部（含 content-length 与长缓存），无响应体
        head_script = spa_client.head("/assets/app-abc123.js")
        assert head_script.status_code == 200
        assert head_script.content == b""
        assert head_script.headers["content-length"] == str(len('console.log("tsb-spa");'))
        assert head_script.headers["content-type"].startswith("text/javascript")
        assert "immutable" in head_script.headers["cache-control"]
        head_missing = spa_client.head("/assets/nope.js")
        assert head_missing.status_code == 404

        missing = spa_client.get("/assets/nope.js")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "TSB_NOT_FOUND"
        for traversal in (
            "/assets/..%2Fsecret.txt",
            "/assets/%2e%2e%2fsecret.txt",
            "/assets/..%2F..%2Fetc%2Fpasswd",
        ):
            response = spa_client.get(traversal)
            assert response.status_code == 404, traversal
            assert b"TOP-SECRET" not in response.content
        assert spa_client.get("/api/me").status_code == 401
        assert (
            spa_client.get(
                "/api/me", headers=sign_headers(path="/api/me")
            ).status_code
            == 200
        )
