from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.engine import FakeTorrentEngine, UnavailableEngine
from app.main import create_app
from app.tasks import parse_btih
from tests.conftest import TEST_SECRET, sign_headers

BTIH = "a" * 40
MAGNET = f"magnet:?xt=urn:btih:{BTIH}&dn=Demo"


def _signed(method: str, path: str, **extra: str) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers.update(extra)
    return headers


def _create_task(
    client: TestClient,
    magnet: str = MAGNET,
    title: str | None = "Demo",
) -> dict[str, Any]:
    body: dict[str, Any] = {"magnet": magnet}
    if title is not None:
        body["title"] = title
    response = client.post(
        "/api/tasks", json=body, headers=_signed("POST", "/api/tasks")
    )
    assert response.status_code == 201, response.text
    return response.json()["task"]


def _list_tasks(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/api/tasks", headers=_signed("GET", "/api/tasks"))
    assert response.status_code == 200
    return response.json()["items"]


def test_parse_btih_supports_hex_and_base32() -> None:
    assert parse_btih(MAGNET) == BTIH
    base32 = "MFRGGZDFMZTWQ2LKNNWG23TPOBYXE43U"  # "abcdefghijklmnop" 的 base32
    result = parse_btih(f"magnet:?xt=urn:btih:{base32}&dn=x")
    assert result is not None and len(result) == 40
    assert parse_btih("magnet:?xt=urn:sha1:abc") is None
    assert parse_btih("http://example.com") is None
    assert parse_btih("magnet:?xt=urn:btih:xyz") is None


def test_create_task_inserts_row_creates_dir_and_deduplicates(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    first = _create_task(client)
    assert first["btih"] == BTIH
    assert first["state"] == "fetching_metadata"
    assert first["title"] == "Demo"
    assert first["save_path"] == f"data/{BTIH}"
    assert first["progress"] == 0.0
    assert (settings.data_dir / BTIH).is_dir()
    assert engine.added == [BTIH]

    second = client.post(
        "/api/tasks",
        json={"magnet": MAGNET.replace("Demo", "Other")},
        headers=_signed("POST", "/api/tasks"),
    )
    assert second.status_code == 200
    body = second.json()
    assert body["duplicate"] is True
    assert body["task"]["id"] == first["id"]
    assert len(_list_tasks(client)) == 1


def test_create_task_validation_and_game_id_path(client: TestClient, settings: Settings) -> None:
    bad_magnet = client.post(
        "/api/tasks",
        json={"magnet": "not-a-magnet"},
        headers=_signed("POST", "/api/tasks"),
    )
    assert bad_magnet.status_code == 400
    assert bad_magnet.json()["error"]["code"] == "TSB_INVALID_MAGNET"

    missing = client.post("/api/tasks", json={}, headers=_signed("POST", "/api/tasks"))
    assert missing.status_code == 400

    both = client.post(
        "/api/tasks",
        json={"game_id": 1, "magnet": MAGNET},
        headers=_signed("POST", "/api/tasks"),
    )
    assert both.status_code == 400

    not_json = client.post(
        "/api/tasks", content=b"{bad", headers={**_signed("POST", "/api/tasks"), "content-type": "application/json"}
    )
    assert not_json.status_code == 400
    assert not_json.json()["error"]["code"] == "TSB_INVALID_REQUEST"

    missing_game = client.post(
        "/api/tasks",
        json={"game_id": 999},
        headers=_signed("POST", "/api/tasks"),
    )
    assert missing_game.status_code == 404
    assert missing_game.json()["error"]["code"] == "TSB_GAME_NOT_FOUND"

    # 直接写入一条目录游戏记录（S2 未实现前的 game_id 创建路径）
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "INSERT INTO catalog_sources (name, type, url, created_at, updated_at) "
            "VALUES ('test', 'json_url', 'https://example.test/catalog.json', 1, 1)"
        )
        source_id = conn.execute("SELECT id FROM catalog_sources WHERE name = 'test'").fetchone()[0]
        conn.execute(
            "INSERT INTO games (topic_id, exported_topic_id, source_id, title, magnet, first_seen_at, updated_at) "
            "VALUES ('t1', 't1', ?, 'Game Title', ?, 1, 1)",
            (source_id, MAGNET),
        )
        game_id = conn.execute("SELECT id FROM games WHERE topic_id = 't1'").fetchone()[0]
    finally:
        conn.close()
    created = client.post(
        "/api/tasks",
        json={"game_id": int(game_id)},
        headers=_signed("POST", "/api/tasks"),
    )
    assert created.status_code == 201
    task = created.json()["task"]
    assert task["topic_id"] == "t1"
    assert task["title"] == "Game Title"


def test_task_status_sync_and_metadata_title_update(
    client: TestClient, engine: FakeTorrentEngine
) -> None:
    task = _create_task(client, title=None)
    assert task["title"] == BTIH  # 元数据未就绪前回退 btih
    engine.set_snapshot(
        BTIH,
        state="downloading",
        name="Demo Game",
        has_metadata=True,
        progress=0.5,
        total_size=4096,
        downloaded_bytes=2048,
        uploaded_bytes=512,
        ratio=0.25,
        dl_rate=1024,
        ul_rate=256,
        num_peers=3,
        num_seeds=1,
    )
    detail = client.get(
        f"/api/tasks/{task['id']}", headers=_signed("GET", f"/api/tasks/{task['id']}")
    )
    assert detail.status_code == 200
    view = detail.json()["task"]
    assert view["title"] == "Demo Game"
    assert view["state"] == "downloading"
    assert view["progress"] == 0.5
    assert view["total_size"] == 4096
    assert view["downloaded_bytes"] == 2048
    assert view["uploaded_bytes"] == 512
    assert view["ratio"] == 0.25
    assert view["dl_rate"] == 1024 and view["ul_rate"] == 256
    assert view["num_peers"] == 3 and view["num_seeds"] == 1
    assert view["files"] == []

    engine.complete(BTIH)
    listed = _list_tasks(client)[0]
    assert listed["state"] == "seeding"
    assert listed["progress"] == 1.0
    assert listed["completed_at"] is not None


def test_task_pause_resume_recheck_patch_and_errors(
    client: TestClient, engine: FakeTorrentEngine
) -> None:
    task = _create_task(client)
    task_id = task["id"]
    pause_path = f"/api/tasks/{task_id}/pause"
    paused = client.post(pause_path, headers=_signed("POST", pause_path))
    assert paused.status_code == 200
    assert paused.json()["task"]["state"] == "paused"
    assert engine.status(BTIH).state == "paused"

    resume_path = f"/api/tasks/{task_id}/resume"
    engine.set_snapshot(BTIH, has_metadata=True, progress=0.3)
    resumed = client.post(resume_path, headers=_signed("POST", resume_path))
    assert resumed.status_code == 200
    assert resumed.json()["task"]["state"] == "downloading"

    recheck_path = f"/api/tasks/{task_id}/recheck"
    rechecked = client.post(recheck_path, headers=_signed("POST", recheck_path))
    assert rechecked.status_code == 200
    assert rechecked.json()["task"]["state"] == "checking"

    patch_path = f"/api/tasks/{task_id}"
    patched = client.patch(
        patch_path,
        json={"download_limit": 1024, "upload_limit": 2048, "seeding": False, "title": "New Title"},
        headers=_signed("PATCH", patch_path),
    )
    assert patched.status_code == 200
    view = patched.json()["task"]
    assert view["download_limit"] == 1024
    assert view["upload_limit"] == 2048
    assert view["seeding"] is False
    assert view["title"] == "New Title"

    for bad in ({"download_limit": -1}, {"upload_limit": "x"}, {"seeding": "yes"}, {"title": "  "}, {}):
        response = client.patch(patch_path, json=bad, headers=_signed("PATCH", patch_path))
        assert response.status_code == 400, bad
        assert response.json()["error"]["code"] == "TSB_INVALID_REQUEST"

    missing = client.get("/api/tasks/9999", headers=_signed("GET", "/api/tasks/9999"))
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "TSB_TASK_NOT_FOUND"


def test_task_delete_keeps_or_removes_data(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    task = _create_task(client)
    data_dir = settings.data_dir / BTIH
    payload = data_dir / "video.bin"
    payload.write_bytes(b"hello")
    delete_path = f"/api/tasks/{task['id']}"
    kept = client.delete(f"{delete_path}?delete_data=false", headers=_signed("DELETE", f"{delete_path}?delete_data=false"))
    assert kept.status_code == 200
    assert kept.json() == {"deleted": True, "id": task["id"], "data_deleted": False}
    assert engine.removed == [BTIH]
    assert payload.is_file()
    assert _list_tasks(client) == []

    other_btih = "b" * 40
    other = _create_task(
        client, magnet=f"magnet:?xt=urn:btih:{other_btih}&dn=Two", title="Two"
    )
    other_dir = settings.data_dir / other_btih
    (other_dir / "x.bin").write_bytes(b"x")
    delete_path2 = f"/api/tasks/{other['id']}"
    removed = client.delete(
        f"{delete_path2}?delete_data=true", headers=_signed("DELETE", f"{delete_path2}?delete_data=true")
    )
    assert removed.status_code == 200
    assert removed.json()["data_deleted"] is True
    assert not other_dir.exists()


def test_task_engine_unavailable_marks_error_and_fails_loud(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path / "data", gateway_secret=TEST_SECRET)
    with TestClient(create_app(settings, engine=UnavailableEngine("libtorrent missing"))) as local:
        response = local.post(
            "/api/tasks", json={"magnet": MAGNET}, headers=_signed("POST", "/api/tasks")
        )
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "TSB_ENGINE_ERROR"
        assert "libtorrent missing" in response.json()["error"]["message"]
        listed = local.get("/api/tasks", headers=_signed("GET", "/api/tasks")).json()["items"]
        assert listed and listed[0]["state"] == "error"
        assert "libtorrent missing" in (listed[0]["error"] or "")
        assert local.get("/healthz").status_code == 200


def test_restore_on_startup_reuses_paused_state(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path / "data", gateway_secret=TEST_SECRET)
    engine1 = FakeTorrentEngine(settings)
    with TestClient(create_app(settings, engine=engine1)) as first:
        task = _create_task(first)
        pause_path = f"/api/tasks/{task['id']}/pause"
        assert first.post(pause_path, headers=_signed("POST", pause_path)).status_code == 200

    engine2 = FakeTorrentEngine(settings)
    with TestClient(create_app(settings, engine=engine2)) as second:
        assert BTIH in engine2.added
        items = _list_tasks(second)
        assert len(items) == 1
        assert items[0]["state"] == "paused"
        assert items[0]["id"] == task["id"]


def test_system_stats_endpoint(client: TestClient) -> None:
    _create_task(client)
    response = client.get("/api/system/stats", headers=_signed("GET", "/api/system/stats"))
    assert response.status_code == 200
    stats = response.json()
    assert stats["engine_ready"] is True
    assert stats["listen_port"] == 6881
    assert stats["task_counts"].get("fetching_metadata") == 1
    assert stats["free_space"] > 0


def test_landing_page_has_minimal_app_ui(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert 'id="add-form"' in response.text
    assert 'id="tasks"' in response.text
    assert 'id="shares"' in response.text
    assert "/api/tasks" in response.text
    assert "/assets/" not in response.text
