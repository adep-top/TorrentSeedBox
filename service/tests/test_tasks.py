from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.engine import ENGINE_UNAVAILABLE_MSG, FakeTorrentEngine, UnavailableEngine
from app.main import create_app
from app.tasks import parse_btih
from tests.conftest import TEST_SECRET, delete_confirmed, sign_headers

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
    snapshot = engine.status(BTIH)
    assert snapshot is not None
    assert snapshot.state == "paused"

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


def test_task_patch_selected_file_validates_and_persists(client: TestClient) -> None:
    task = _create_task(client)
    task_id = task["id"]
    patch_path = f"/api/tasks/{task_id}"

    ok = client.patch(
        patch_path,
        json={"selected_file": "sub/pkg.nsp"},
        headers=_signed("PATCH", patch_path),
    )
    assert ok.status_code == 200
    assert ok.json()["task"]["selected_file"] == "sub/pkg.nsp"

    for bad in (
        {"selected_file": "/abs/pkg.nsp"},
        {"selected_file": "a/../b.nsp"},
        {"selected_file": "a\\b.nsp"},
    ):
        resp = client.patch(patch_path, json=bad, headers=_signed("PATCH", patch_path))
        assert resp.status_code == 400, bad
        assert resp.json()["error"]["code"] == "TSB_INVALID_REQUEST"

    clear = client.patch(
        patch_path,
        json={"selected_file": "   "},
        headers=_signed("PATCH", patch_path),
    )
    assert clear.status_code == 200
    assert clear.json()["task"]["selected_file"] is None


def test_task_delete_keeps_or_removes_data(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    task = _create_task(client)
    data_dir = settings.data_dir / BTIH
    payload = data_dir / "video.bin"
    payload.write_bytes(b"hello")
    delete_path = f"/api/tasks/{task['id']}"
    kept_url = f"{delete_path}?delete_data=false"
    kept = delete_confirmed(client, kept_url, _signed("DELETE", kept_url))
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
    removed_url = f"{delete_path2}?delete_data=true"
    removed = delete_confirmed(client, removed_url, _signed("DELETE", removed_url))
    assert removed.status_code == 200
    assert removed.json()["data_deleted"] is True
    assert not other_dir.exists()


def test_task_engine_unavailable_marks_error_and_fails_loud(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path / "data", gateway_secret=TEST_SECRET)
    # reason 仅为内部排障信息，对外错误文案不得携带原始模块名 / 异常串。
    with TestClient(create_app(settings, engine=UnavailableEngine("libtorrent missing"))) as local:
        response = local.post(
            "/api/tasks", json={"magnet": MAGNET}, headers=_signed("POST", "/api/tasks")
        )
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "TSB_ENGINE_ERROR"
        assert ENGINE_UNAVAILABLE_MSG in response.json()["error"]["message"]
        assert "libtorrent missing" not in response.json()["error"]["message"]
        listed = local.get("/api/tasks", headers=_signed("GET", "/api/tasks")).json()["items"]
        assert listed and listed[0]["state"] == "error"
        assert ENGINE_UNAVAILABLE_MSG in (listed[0]["error"] or "")
        assert "libtorrent missing" not in (listed[0]["error"] or "")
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


def test_landing_page_has_minimal_app_ui(landing_fallback_client: TestClient) -> None:
    response = landing_fallback_client.get("/")
    assert response.status_code == 200
    assert 'id="add-form"' in response.text
    assert 'id="tasks"' in response.text
    assert 'id="shares"' in response.text
    assert "/api/tasks" in response.text
    assert "/assets/" not in response.text


IMPORT_PATH = "/api/tasks/import"


def _make_import_dir(settings: Settings, relative: str, filename: str = "payload.bin") -> Path:
    target = settings.data_root / relative
    target.mkdir(parents=True, exist_ok=True)
    (target / filename).write_bytes(b"existing-data")
    return target


def test_import_task_with_magnet_seed_mode_and_duplicate(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    imported_dir = _make_import_dir(settings, "data/imports/sample")
    response = client.post(
        IMPORT_PATH,
        json={
            "path": "data/imports/sample",
            "magnet": MAGNET,
            "title": "Imported",
            "seed_mode": True,
        },
        headers=_signed("POST", IMPORT_PATH),
    )
    assert response.status_code == 201, response.text
    task = response.json()["task"]
    assert task["btih"] == BTIH
    assert task["title"] == "Imported"
    assert task["save_path"] == "data/imports/sample"
    assert task["notes"] == "import:data/imports/sample (seed_mode)"
    assert task["state"] == "seeding"
    assert task["progress"] == 1.0
    assert engine.seed_modes[BTIH] is True
    assert engine.added == [BTIH]
    assert imported_dir.is_dir()
    assert (imported_dir / "payload.bin").read_bytes() == b"existing-data"

    again = client.post(
        IMPORT_PATH,
        json={"path": "data/imports/sample", "magnet": MAGNET},
        headers=_signed("POST", IMPORT_PATH),
    )
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["task"]["id"] == task["id"]
    assert len(_list_tasks(client)) == 1

    delete_path = f"/api/tasks/{task['id']}?delete_data=true"
    removed = delete_confirmed(client, delete_path, _signed("DELETE", delete_path))
    assert removed.status_code == 200
    assert removed.json()["data_deleted"] is True
    assert not imported_dir.exists()


def test_import_task_infers_btih_matches_catalog_and_game_id(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    catalog_magnet = f"magnet:?xt=urn:btih:{BTIH}&dn=Catalog+Game&tr=http://tracker.test/announce"
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "INSERT INTO catalog_sources (name, type, url, created_at, updated_at) "
            "VALUES ('test', 'json_url', 'https://example.test/catalog.json', 1, 1)"
        )
        source_id = conn.execute(
            "SELECT id FROM catalog_sources WHERE name = 'test'"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO games (topic_id, exported_topic_id, source_id, title, btih, magnet, "
            "first_seen_at, updated_at) VALUES ('t9', 't9', ?, 'Catalog Game', ?, ?, 1, 1)",
            (source_id, BTIH, catalog_magnet),
        )
        game2_btih = "d" * 40
        game2_magnet = f"magnet:?xt=urn:btih:{game2_btih}&dn=Game+Two"
        conn.execute(
            "INSERT INTO games (topic_id, exported_topic_id, source_id, title, btih, magnet, "
            "first_seen_at, updated_at) VALUES ('t10', 't10', ?, 'Game Two', ?, ?, 1, 1)",
            (source_id, game2_btih, game2_magnet),
        )
        game2_id = conn.execute(
            "SELECT id FROM games WHERE topic_id = 't10'"
        ).fetchone()[0]
    finally:
        conn.close()

    # 未提供 magnet/game_id：目录名即 btih，匹配目录库取 magnet/title/topic；默认全量校验
    _make_import_dir(settings, f"data/{BTIH}", "game.nsp")
    inferred = client.post(
        IMPORT_PATH,
        json={"path": f"data/{BTIH}"},
        headers=_signed("POST", IMPORT_PATH),
    )
    assert inferred.status_code == 201, inferred.text
    task = inferred.json()["task"]
    assert task["btih"] == BTIH
    assert task["title"] == "Catalog Game"
    assert task["topic_id"] == "t9"
    assert task["magnet"] == catalog_magnet
    assert task["save_path"] == f"data/{BTIH}"
    assert task["state"] == "fetching_metadata"
    assert task["notes"] == f"import:data/{BTIH}"
    assert engine.seed_modes[BTIH] is False

    # 目录库无匹配：使用最小 btih magnet，标题回退 btih
    unmatched_btih = "c" * 40
    _make_import_dir(settings, f"data/{unmatched_btih}", "x.bin")
    unmatched = client.post(
        IMPORT_PATH,
        json={"path": f"data/{unmatched_btih}"},
        headers=_signed("POST", IMPORT_PATH),
    )
    assert unmatched.status_code == 201, unmatched.text
    view = unmatched.json()["task"]
    assert view["magnet"] == f"magnet:?xt=urn:btih:{unmatched_btih}"
    assert view["title"] == unmatched_btih
    assert view["topic_id"] is None

    # 手动指定任务：任意目录名 + game_id
    _make_import_dir(settings, "data/imports/manual", "manual.bin")
    manual = client.post(
        IMPORT_PATH,
        json={"path": "data/imports/manual", "game_id": int(game2_id)},
        headers=_signed("POST", IMPORT_PATH),
    )
    assert manual.status_code == 201, manual.text
    manual_task = manual.json()["task"]
    assert manual_task["btih"] == game2_btih
    assert manual_task["title"] == "Game Two"
    assert manual_task["topic_id"] == "t10"
    assert manual_task["magnet"] == game2_magnet
    assert manual_task["save_path"] == "data/imports/manual"


def test_import_task_validation_errors(client: TestClient, settings: Settings) -> None:
    _make_import_dir(settings, "data/imports/ok")
    (settings.data_dir / "empty").mkdir(parents=True)
    dot_only = settings.data_dir / "dotonly"
    dot_only.mkdir()
    (dot_only / ".DS_Store").write_bytes(b"x")
    cases = [
        ({}, 400, "TSB_INVALID_REQUEST"),
        ({"path": ""}, 400, "TSB_INVALID_REQUEST"),
        ({"path": 123}, 400, "TSB_INVALID_REQUEST"),
        ({"path": "data/imports/ok", "magnet": MAGNET, "game_id": 1}, 400, "TSB_INVALID_REQUEST"),
        ({"path": "data/imports/ok", "magnet": MAGNET, "seed_mode": "yes"}, 400, "TSB_INVALID_REQUEST"),
        ({"path": "data/imports/ok", "magnet": MAGNET, "title": 5}, 400, "TSB_INVALID_REQUEST"),
        ({"path": "data/imports/ok", "game_id": "1"}, 400, "TSB_INVALID_REQUEST"),
        ({"path": "data"}, 400, "TSB_IMPORT_PATH_INVALID"),
        ({"path": "data/."}, 400, "TSB_IMPORT_PATH_INVALID"),
        ({"path": "config"}, 400, "TSB_IMPORT_PATH_INVALID"),
        ({"path": "config/app.db"}, 400, "TSB_IMPORT_PATH_INVALID"),
        ({"path": "../escape"}, 400, "TSB_IMPORT_PATH_INVALID"),
        ({"path": "/etc"}, 400, "TSB_IMPORT_PATH_INVALID"),
        ({"path": "data/imports/missing"}, 400, "TSB_IMPORT_PATH_INVALID"),
        ({"path": "data/empty"}, 400, "TSB_IMPORT_PATH_INVALID"),
        ({"path": "data/dotonly"}, 400, "TSB_IMPORT_PATH_INVALID"),
        ({"path": "data/imports/ok"}, 400, "TSB_INVALID_REQUEST"),
        ({"path": "data/imports/ok", "magnet": "not-a-magnet"}, 400, "TSB_INVALID_MAGNET"),
        ({"path": "data/imports/ok", "game_id": 999}, 404, "TSB_GAME_NOT_FOUND"),
    ]
    for body, status, code in cases:
        response = client.post(IMPORT_PATH, json=body, headers=_signed("POST", IMPORT_PATH))
        assert response.status_code == status, (body, response.status_code, response.text)
        assert response.json()["error"]["code"] == code, (body, response.text)
    assert _list_tasks(client) == []


BATCH_PATH = "/api/tasks/import/batch"
B_BTIH = "b" * 40


def test_import_batch_scans_subdirs_imports_and_skips_invalid(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    # 两个合法 infohash 目录（有数据）→ imported
    _make_import_dir(settings, f"data/import-batch/{BTIH}", "a.bin")
    _make_import_dir(settings, f"data/import-batch/{B_BTIH}", "b.bin")
    # 空目录 → skipped；非法名目录（有数据但名字不是 infohash）→ skipped
    (settings.data_root / "data/import-batch/emptydir").mkdir(parents=True)
    junk = settings.data_root / "data/import-batch/random-name"
    junk.mkdir(parents=True)
    (junk / "junk.bin").write_bytes(b"junk")

    resp = client.post(
        BATCH_PATH,
        json={"parent_path": "data/import-batch", "seed_mode": True},
        headers=_signed("POST", BATCH_PATH),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 4
    assert body["imported"] == 2
    assert body["skipped"] == 2
    assert body["duplicate"] == 0
    assert body["failed"] == 0

    by_path = {item["path"]: item for item in body["items"]}
    assert by_path[f"data/import-batch/{BTIH}"]["status"] == "imported"
    assert by_path[f"data/import-batch/{B_BTIH}"]["status"] == "imported"
    assert by_path["data/import-batch/emptydir"]["status"] == "skipped"
    assert by_path["data/import-batch/random-name"]["status"] == "skipped"

    tasks = _list_tasks(client)
    assert {t["btih"] for t in tasks} == {BTIH, B_BTIH}
    assert all(engine.seed_modes[t["btih"]] is True for t in tasks)


def test_import_batch_rejects_parent_outside_data(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    resp = client.post(
        BATCH_PATH,
        json={"parent_path": "../escape"},
        headers=_signed("POST", BATCH_PATH),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "TSB_IMPORT_PATH_INVALID"


def test_import_batch_duplicate_is_marked(
    client: TestClient, settings: Settings, engine: FakeTorrentEngine
) -> None:
    _make_import_dir(settings, f"data/import-batch/{BTIH}", "a.bin")
    # 先单任务导入一次
    first = client.post(
        IMPORT_PATH,
        json={"path": f"data/import-batch/{BTIH}", "seed_mode": True},
        headers=_signed("POST", IMPORT_PATH),
    )
    assert first.status_code == 201

    resp = client.post(
        BATCH_PATH,
        json={"parent_path": "data/import-batch"},
        headers=_signed("POST", BATCH_PATH),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["duplicate"] == 1
    assert body["imported"] == 0
    dup = next(i for i in body["items"] if i["status"] == "duplicate")
    assert dup["btih"] == BTIH
