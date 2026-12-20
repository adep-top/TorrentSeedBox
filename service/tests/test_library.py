from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.torrent_builder import bdecode, bencode, build_magnet, build_torrent, format_size_text
from tests.conftest import sign_headers


def _png(width: int = 64, height: int = 48, color: tuple[int, int, int] = (80, 140, 255)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _auth(method: str, path: str) -> dict[str, str]:
    return sign_headers(method=method, path=path)


def _upload_bytes(
    client: TestClient,
    *,
    folder: str,
    relative_path: str,
    data: bytes,
    chunk_size: int = 4,
) -> dict[str, Any]:
    path = "/api/library/uploads"
    start = client.post(
        path,
        json={
            "filename": relative_path.split("/")[-1],
            "relative_path": relative_path,
            "folder": folder,
            "total_size": len(data),
        },
        headers=_auth("POST", path),
    )
    assert start.status_code == 201, start.text
    upload = start.json()
    upload_id = upload["upload_id"]
    offset = 0
    while offset < len(data):
        chunk = data[offset : offset + chunk_size]
        chunk_path = f"/api/library/uploads/{upload_id}/chunk?offset={offset}"
        response = client.put(chunk_path, content=chunk, headers=_auth("PUT", chunk_path))
        assert response.status_code == 200, response.text
        offset += len(chunk)
        assert response.json()["received"] == offset
    complete_path = f"/api/library/uploads/{upload_id}/complete"
    complete = client.post(complete_path, headers=_auth("POST", complete_path))
    assert complete.status_code == 200, complete.text
    return complete.json()


def _wait_job(client: TestClient, job_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        path = f"/api/library/jobs/{job_id}"
        response = client.get(path, headers=_auth("GET", path))
        assert response.status_code == 200, response.text
        job = response.json()
        if job["status"] != "running":
            return job
        time.sleep(0.03)
    raise AssertionError("制种任务超时")


def _sync_simple_source(settings: Settings, client: TestClient) -> None:
    relative = "data/upstream/simple.json"
    path = settings.data_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = [
        {
            "topic_id": "up-1",
            "title": "Upstream Game",
            "size": "1.00 GB",
            "magnet": f"magnet:?xt=urn:btih:{'a' * 40}&dn=up",
            "genre": "Action",
            "developer": "UpDev",
        }
    ]
    path.write_text(json.dumps(entries), encoding="utf-8")
    created = client.post(
        "/api/catalog/sources",
        json={
            "name": "本地源",
            "type": "local_file",
            "url": relative,
            "priority": 10,
            "enabled": True,
        },
        headers=_auth("POST", "/api/catalog/sources"),
    )
    assert created.status_code == 201, created.text
    synced = client.post("/api/catalog/sync", json={}, headers=_auth("POST", "/api/catalog/sync"))
    assert synced.status_code == 200, synced.text


def test_torrent_builder_multi_single_and_magnet(tmp_path: Path) -> None:
    game = tmp_path / "MyGame"
    (game / "sub").mkdir(parents=True)
    (game / "a.txt").write_bytes(b"hello world" * 2000)
    (game / "sub" / "b.bin").write_bytes(bytes(range(256)) * 300)
    (game / ".DS_Store").write_bytes(b"junk")

    built = build_torrent(game, trackers=["https://t1.example/announce", "udp://t2.example:80"], comment="demo")
    decoded = bdecode(built.torrent_bytes)
    info = decoded[b"info"]
    import hashlib

    assert hashlib.sha1(bencode(info)).hexdigest() == built.info_hash
    assert info[b"name"] == b"MyGame"
    assert info[b"piece length"] == built.piece_length
    assert len(info[b"pieces"]) == built.piece_count * 20
    assert built.total_size == 22000 + 76800
    assert built.file_count == 2
    assert [entry.path for entry in built.files] == ["a.txt", "sub/b.bin"]
    assert decoded[b"announce"] == b"https://t1.example/announce"
    assert decoded[b"announce-list"] == [
        [b"https://t1.example/announce"],
        [b"udp://t2.example:80"],
    ]
    assert built.magnet.startswith(f"magnet:?xt=urn:btih:{built.info_hash}")
    assert "dn=MyGame" in built.magnet
    assert "tr=https%3A%2F%2Ft1.example%2Fannounce" in built.magnet

    single = build_torrent(game / "a.txt")
    single_info = bdecode(single.torrent_bytes)[b"info"]
    assert single_info[b"length"] == 22000
    assert single_info[b"name"] == b"a.txt"
    assert single.magnet == build_magnet(single.info_hash, name="a.txt")
    assert format_size_text(1536) == "1.50 KB"
    assert format_size_text(1024**3) == "1.00 GB"


def test_upload_publish_seed_catalog_and_publish_export(
    client: TestClient, settings: Settings, engine: Any
) -> None:
    # 1) 分片上传两个文件（含子目录）
    first = _upload_bytes(client, folder="MyGame", relative_path="readme.txt", data=b"hello world " * 50)
    second = _upload_bytes(client, folder="MyGame", relative_path="sub/data.bin", data=bytes(range(256)) * 40)
    assert first["path"] == "data/library/MyGame/readme.txt"
    assert second["path"] == "data/library/MyGame/sub/data.bin"
    assert (settings.data_dir / "library" / "MyGame" / "sub" / "data.bin").is_file()

    # 2) 浏览与检查
    browse_path = "/api/library/browse?path=data/library"
    browse = client.get(browse_path, headers=_auth("GET", browse_path))
    assert browse.status_code == 200, browse.text
    assert [entry["name"] for entry in browse.json()["entries"]] == ["MyGame"]

    inspect_path = "/api/library/inspect?path=data/library/MyGame"
    inspect = client.get(inspect_path, headers=_auth("GET", inspect_path))
    assert inspect.status_code == 200, inspect.text
    source = inspect.json()["source"]
    assert source["kind"] == "dir"
    assert source["name"] == "MyGame"
    assert source["file_count"] == 2
    assert source["total_size"] == 600 + 10240
    assert source["save_path"] == "data/library"

    # 3) 制种并开始做种（同时创建自建游戏）
    publish_path = "/api/library/publish"
    started = client.post(
        publish_path,
        json={
            "path": "data/library/MyGame",
            "game": {
                "title": "测试自建游戏",
                "description": "由上传目录制种的游戏",
                "developer": "本地工作室",
                "genre": "Action",
                "year": "2026",
            },
        },
        headers=_auth("POST", publish_path),
    )
    assert started.status_code == 202, started.text
    job_id = started.json()["job_id"]
    game_id = started.json()["game_id"]
    assert started.json()["game"]["is_custom"] is True

    job = _wait_job(client, job_id)
    assert job["status"] == "done", job
    result = job["result"]
    btih = result["btih"]
    assert len(btih) == 40
    assert result["magnet"].startswith(f"magnet:?xt=urn:btih:{btih}")
    assert result["torrent_url"] == f"/t/{btih}.torrent"
    assert result["size_bytes"] == 10840
    assert result["name"] == "MyGame"
    assert result["file_count"] == 2
    assert result["task"]["state"] == "seeding"
    assert result["task"]["notes"].startswith("library:MyGame")
    assert engine.seed_modes[btih] is True
    assert engine.torrent_files[btih].endswith(f"{btih}.torrent")
    assert result["game"]["magnet"] == result["magnet"]
    assert result["game"]["btih"] == btih
    assert result["game"]["size_bytes"] == 10840
    assert result["game"]["size"] == format_size_text(10840)

    # 4) 公开下载 .torrent 并校验 info_hash
    torrent_url = f"/t/{btih}.torrent"
    torrent_response = client.get(torrent_url)
    assert torrent_response.status_code == 200, torrent_response.text
    assert torrent_response.headers["content-type"].startswith("application/x-bittorrent")
    decoded = bdecode(torrent_response.content)
    import hashlib

    assert hashlib.sha1(bencode(decoded[b"info"])).hexdigest() == btih
    assert decoded[b"info"][b"name"] == b"MyGame"
    assert client.head(torrent_url).status_code == 200
    assert client.get(f"/t/{'b' * 40}.torrent").status_code == 404

    # 5) 自建游戏列表 / 目录匿名可读
    games_path = "/api/library/games"
    custom_list = client.get(games_path, headers=_auth("GET", games_path))
    assert custom_list.status_code == 200, custom_list.text
    assert custom_list.json()["total"] == 1
    assert custom_list.json()["items"][0]["id"] == game_id

    catalog = client.get("/api/catalog/games", params={"q": "测试自建游戏"})
    assert catalog.status_code == 200, catalog.text
    assert any(item["id"] == game_id and item["is_custom"] for item in catalog.json()["items"])
    detail = client.get(f"/api/catalog/games/{game_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["game"]["btih"] == btih
    assert "has_task" not in detail.json()["game"]  # 匿名访客裁剪任务字段

    # 6) 目录发布包含自建游戏
    rebuild_path = "/api/publish/rebuild"
    rebuilt = client.post(rebuild_path, json={}, headers=_auth("POST", rebuild_path))
    assert rebuilt.status_code == 200, rebuilt.text
    export_path = settings.exports_dir / "zh_hans" / "ZH_Hans_catalog.json"
    entries = json.loads(export_path.read_text(encoding="utf-8"))
    custom_entries = [item for item in entries if item.get("topic_id", "").startswith("custom-")]
    assert len(custom_entries) == 1
    assert custom_entries[0]["title"] == "测试自建游戏"
    assert custom_entries[0]["magnet"] == result["magnet"]
    assert custom_entries[0]["size"] == format_size_text(10840)


def test_custom_game_crud_images_sync_preserved_and_tombstone(
    client: TestClient, settings: Settings
) -> None:
    create_path = "/api/library/games"
    created = client.post(
        create_path,
        json={
            "title": "手工自建游戏",
            "description": "版本说明",
            "developer": "Studio",
            "publisher": "Pub",
            "genre": "RPG",
            "year": "2025",
            "version": "1.2",
            "titles": "别名一|别名二",
            "interface_lang": "中文",
            "magnet": f"magnet:?xt=urn:btih:{'c' * 40}&dn=manual",
        },
        headers=_auth("POST", create_path),
    )
    assert created.status_code == 201, created.text
    game = created.json()
    game_id = game["id"]
    assert game_id >= 1_000_000_000
    assert game["is_custom"] is True
    assert game["title"] == "手工自建游戏"
    assert game["titles"] == ["别名一", "别名二"]
    assert game["screenshots"] == []
    assert game["cover"] == ""

    # 上传封面与截图（原始图片字节）
    img_path = f"/api/library/games/{game_id}/images?kind=cover"
    cover_resp = client.post(
        img_path, content=_png(), headers={**_auth("POST", img_path), "Content-Type": "image/png"}
    )
    assert cover_resp.status_code == 200, cover_resp.text
    cover = cover_resp.json()["cover"]
    assert cover.startswith("/media/custom/") and cover.endswith(".webp")
    media = client.get(cover)
    assert media.status_code == 200
    assert media.headers["content-type"] == "image/webp"
    assert media.content[:4] == b"RIFF" and media.content[8:12] == b"WEBP"

    shots: list[str] = []
    for index in range(2):
        shot_path = f"/api/library/games/{game_id}/images?kind=screenshot"
        resp = client.post(
            shot_path,
            content=_png(color=(10 + index * 80, 20, 30)),
            headers={**_auth("POST", shot_path), "Content-Type": "image/png"},
        )
        assert resp.status_code == 200, resp.text
        shots = resp.json()["screenshots"]
    assert len(shots) == 2
    assert all(item.startswith("/media/custom/") for item in shots)

    # 编辑详情 + 截图排序
    update_path = f"/api/library/games/{game_id}"
    updated = client.put(
        update_path,
        json={
            "title": "手工自建游戏（重制版）",
            "description": "新说明",
            "screenshots": list(reversed(shots)),
            "titles": ["新别名"],
        },
        headers=_auth("PUT", update_path),
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["title"] == "手工自建游戏（重制版）"
    assert body["screenshots"] == list(reversed(shots))
    assert body["titles"] == ["新别名"]

    # 上游同步后自建游戏仍保留
    _sync_simple_source(settings, client)
    catalog = client.get("/api/catalog/games", params={"q": "手工自建游戏"})
    ids = {item["id"] for item in catalog.json()["items"]}
    assert game_id in ids
    assert len(catalog.json()["items"]) == 1
    upstream = client.get("/api/catalog/games", params={"q": "Upstream Game"})
    assert len(upstream.json()["items"]) == 1
    assert upstream.json()["items"][0]["is_custom"] is False

    # 目录发布：封面/截图为 public_base_url 绝对地址
    rebuild_path = "/api/publish/rebuild"
    rebuilt = client.post(rebuild_path, json={}, headers=_auth("POST", rebuild_path))
    assert rebuilt.status_code == 200, rebuilt.text
    entries = json.loads(
        (settings.exports_dir / "zh_hans" / "ZH_Hans_catalog.json").read_text(encoding="utf-8")
    )
    custom = [item for item in entries if item.get("topic_id", "").startswith("custom-")]
    assert len(custom) == 1
    assert custom[0]["cover"] == f"https://box.adep.top{cover}"
    assert custom[0]["screenshots"] == [f"https://box.adep.top{url}" for url in reversed(shots)]

    # 删除一张截图与封面
    delete_shot_url = reversed(shots).__next__()
    delete_path = f"/api/library/games/{game_id}/images?url={delete_shot_url}"
    removed = client.delete(delete_path, headers=_auth("DELETE", delete_path))
    assert removed.status_code == 200, removed.text
    assert len(removed.json()["screenshots"]) == 1
    assert client.get(delete_shot_url).status_code == 404

    cover_delete_path = f"/api/library/games/{game_id}/images?kind=cover&url={cover}"
    cleared = client.delete(cover_delete_path, headers=_auth("DELETE", cover_delete_path))
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["cover"] == ""
    assert client.get(cover).status_code == 404

    # 删除自建游戏后进入 tombstone，且不再出现在目录
    delete_game_path = f"/api/library/games/{game_id}"
    deleted = client.delete(delete_game_path, headers=_auth("DELETE", delete_game_path))
    assert deleted.status_code == 200, deleted.text
    assert client.get(f"/api/catalog/games/{game_id}").status_code == 404
    rebuilt = client.post(rebuild_path, json={}, headers=_auth("POST", rebuild_path))
    assert rebuilt.status_code == 200, rebuilt.text
    assert game_id not in {
        int(item["id"]) for item in client.get("/api/catalog/games").json()["items"]
    }
    entries = json.loads(
        (settings.exports_dir / "zh_hans" / "ZH_Hans_catalog.json").read_text(encoding="utf-8")
    )
    assert not [item for item in entries if str(item.get("topic_id", "")).startswith("custom-")]
    diff = json.loads(
        (settings.exports_dir / "zh_hans" / "catalog_diff.json").read_text(encoding="utf-8")
    )
    assert any(str(topic).startswith("custom-") for topic in diff["deleted_topic_ids"])


def test_local_folder_publish_and_scoped_data_delete(
    client: TestClient, settings: Settings, engine: Any
) -> None:
    root = settings.data_dir / "Games"
    alpha = root / "Alpha"
    beta = root / "Beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    (alpha / "game.bin").write_bytes(b"alpha-data" * 500)
    (beta / "keep.bin").write_bytes(b"beta-data" * 100)

    publish_path = "/api/library/publish"
    started = client.post(
        publish_path,
        json={"path": "data/Games/Alpha", "game": {"title": "Alpha 游戏"}},
        headers=_auth("POST", publish_path),
    )
    assert started.status_code == 202, started.text
    job = _wait_job(client, started.json()["job_id"])
    assert job["status"] == "done", job
    task = job["result"]["task"]
    btih = job["result"]["btih"]
    assert task["save_path"] == "data/Games"
    assert task["notes"] == "library:Alpha"
    assert (settings.data_dir / "Games" / "Alpha" / "game.bin").is_file()
    assert engine.seed_modes[btih] is True

    # 重复发布同一目录：btih 相同，复用已有任务
    started_again = client.post(
        publish_path,
        json={"path": "data/Games/Alpha", "game_id": job["result"]["game_id"]},
        headers=_auth("POST", publish_path),
    )
    job_again = _wait_job(client, started_again.json()["job_id"])
    assert job_again["status"] == "done", job_again
    assert job_again["result"]["duplicate_task"] is True
    assert job_again["result"]["btih"] == btih

    # 删除任务并同时删除数据：只删除 Alpha，不碰同父目录的 Beta
    delete_path = f"/api/tasks/{task['id']}?delete_data=true"
    deleted = client.delete(delete_path, headers=_auth("DELETE", delete_path))
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["data_deleted"] is True
    assert not alpha.exists()
    assert (beta / "keep.bin").is_file()


def test_library_auth_path_upload_validation(client: TestClient, settings: Settings) -> None:
    # 未登录/无签名：管理接口 401
    assert client.get("/api/library/games").status_code == 401
    assert client.get("/api/library/browse").status_code == 401
    assert client.post("/api/library/uploads", json={}).status_code == 401

    # 路径越界/不存在/空目录
    for raw, expected_code in (
        ("/etc", "TSB_LIBRARY_PATH_INVALID"),
        ("data/missing", "TSB_LIBRARY_PATH_INVALID"),
        ("data", "TSB_LIBRARY_PATH_INVALID"),
    ):
        path = f"/api/library/inspect?path={raw}"
        response = client.get(path, headers=_auth("GET", path))
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == expected_code

    empty = settings.data_dir / "EmptyDir"
    empty.mkdir(parents=True)
    empty_path = "/api/library/inspect?path=data/EmptyDir"
    response = client.get(empty_path, headers=_auth("GET", empty_path))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "TSB_LIBRARY_EMPTY"

    # 上传参数校验
    start_path = "/api/library/uploads"
    bad_rel = client.post(
        start_path,
        json={"filename": "x.bin", "relative_path": "../evil.bin", "folder": "G", "total_size": 4},
        headers=_auth("POST", start_path),
    )
    assert bad_rel.status_code == 400
    bad_folder = client.post(
        start_path,
        json={"filename": "x.bin", "relative_path": "x.bin", "folder": "a/b", "total_size": 4},
        headers=_auth("POST", start_path),
    )
    assert bad_folder.status_code == 400
    bad_size = client.post(
        start_path,
        json={"filename": "x.bin", "relative_path": "x.bin", "folder": "G", "total_size": -1},
        headers=_auth("POST", start_path),
    )
    assert bad_size.status_code == 400

    started = client.post(
        start_path,
        json={"filename": "x.bin", "relative_path": "x.bin", "folder": "G", "total_size": 8},
        headers=_auth("POST", start_path),
    )
    assert started.status_code == 201, started.text
    upload_id = started.json()["upload_id"]

    # 偏移不一致 → 409；越界写入 → 400；未完成 → 409
    bad_offset_path = f"/api/library/uploads/{upload_id}/chunk?offset=4"
    bad_offset = client.put(bad_offset_path, content=b"abcd", headers=_auth("PUT", bad_offset_path))
    assert bad_offset.status_code == 409
    assert bad_offset.json()["error"]["code"] == "TSB_UPLOAD_OFFSET"

    chunk_path = f"/api/library/uploads/{upload_id}/chunk?offset=0"
    ok = client.put(chunk_path, content=b"abcd", headers=_auth("PUT", chunk_path))
    assert ok.status_code == 200 and ok.json()["received"] == 4

    overflow_path = f"/api/library/uploads/{upload_id}/chunk?offset=4"
    overflow = client.put(overflow_path, content=b"12345", headers=_auth("PUT", overflow_path))
    assert overflow.status_code == 400

    complete_path = f"/api/library/uploads/{upload_id}/complete"
    incomplete = client.post(complete_path, headers=_auth("POST", complete_path))
    assert incomplete.status_code == 409
    assert incomplete.json()["error"]["code"] == "TSB_UPLOAD_INCOMPLETE"

    # 取消上传并清理临时文件
    cancel_path = f"/api/library/uploads/{upload_id}"
    cancelled = client.delete(cancel_path, headers=_auth("DELETE", cancel_path))
    assert cancelled.status_code == 200
    assert not (settings.data_dir / "library" / ".uploads" / f"{upload_id}.part").exists()

    # 自建游戏标题必填 / 不存在返回 404
    create_path = "/api/library/games"
    missing_title = client.post(create_path, json={}, headers=_auth("POST", create_path))
    assert missing_title.status_code == 400
    missing = client.get(
        "/api/library/games/123", headers=_auth("GET", "/api/library/games/123")
    )
    assert missing.status_code == 404
    assert client.get("/media/custom/not-a-file.webp").status_code == 404