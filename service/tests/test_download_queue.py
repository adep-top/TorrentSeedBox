from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.engine import FakeTorrentEngine
from app.main import create_app
from tests.conftest import delete_confirmed, sign_headers


def _btih(number: int) -> str:
    return f"{number:040x}"


def _magnet(number: int) -> str:
    return f"magnet:?xt=urn:btih:{_btih(number)}&dn=queue-{number}"


def _get(client: TestClient, path: str):
    return client.get(path, headers=sign_headers(path=path))


def _put(client: TestClient, path: str, body: dict[str, Any]):
    return client.put(path, json=body, headers=sign_headers(method="PUT", path=path))


def _post(client: TestClient, path: str, body: dict[str, Any] | None = None):
    headers = sign_headers(method="POST", path=path)
    if body is None:
        return client.post(path, headers=headers)
    return client.post(path, json=body, headers=headers)


def _delete(client: TestClient, path: str):
    return delete_confirmed(client, path, sign_headers(method="DELETE", path=path))


def _create(client: TestClient, number: int) -> dict[str, Any]:
    response = _post(client, "/api/tasks", {"magnet": _magnet(number), "title": f"Q{number}"})
    assert response.status_code == 201, response.text
    return response.json()["task"]


def _items(client: TestClient) -> dict[int, dict[str, Any]]:
    payload = _get(client, "/api/tasks").json()
    result: dict[int, dict[str, Any]] = {}
    for item in payload["items"]:
        result[int(item["title"][1:])] = item
    return result


def test_download_queue_fifo_and_auto_promote_on_pause_and_completion(
    client: TestClient, engine: FakeTorrentEngine
) -> None:
    assert _put(client, "/api/settings", {"bt.max_active_downloads": 2}).status_code == 200
    t1 = _create(client, 1)
    t2 = _create(client, 2)
    t3 = _create(client, 3)
    t4 = _create(client, 4)
    assert t1["state"] == "fetching_metadata"
    assert t2["state"] == "fetching_metadata"
    # 超出并发上限的新任务不再被拒绝：入队等待，引擎暂停，记录排队位置
    assert t3["state"] == "queued"
    assert t3["queue_position"] == 1
    assert t3["auto_paused"] is False
    assert t3["started_at"] is None
    assert t4["state"] == "queued"
    assert t4["queue_position"] == 2
    snapshot3 = engine.status(_btih(3))
    assert snapshot3 is not None
    assert snapshot3.state == "paused"
    snapshot4 = engine.status(_btih(4))
    assert snapshot4 is not None
    assert snapshot4.state == "paused"

    items = _items(client)
    assert items[3]["state"] == "queued" and items[3]["queue_position"] == 1
    assert items[4]["state"] == "queued" and items[4]["queue_position"] == 2
    assert items[1]["queue_position"] is None

    # 暂停活跃任务释放槽位 → 队首 Q3 自动恢复，Q4 前进到第 1 位
    pause_1 = f"/api/tasks/{t1['id']}/pause"
    paused = _post(client, pause_1)
    assert paused.status_code == 200
    assert paused.json()["task"]["state"] == "paused"
    items = _items(client)
    assert items[1]["state"] == "paused"
    assert items[3]["state"] in ("fetching_metadata", "downloading")
    assert items[3]["queue_position"] is None
    assert items[3]["started_at"] is not None
    assert items[4]["state"] == "queued" and items[4]["queue_position"] == 1
    snapshot3 = engine.status(_btih(3))
    assert snapshot3 is not None
    assert snapshot3.state != "paused"
    snapshot4 = engine.status(_btih(4))
    assert snapshot4 is not None
    assert snapshot4.state == "paused"

    # 下载完成进入做种（不再占用下载槽位）→ Q4 自动恢复
    engine.complete(_btih(2))
    items = _items(client)
    assert items[2]["state"] == "seeding"
    assert items[4]["state"] in ("fetching_metadata", "downloading")
    assert items[4]["queue_position"] is None
    snapshot4 = engine.status(_btih(4))
    assert snapshot4 is not None
    assert snapshot4.state != "paused"

    # 队列已空；清理并恢复默认上限
    for task_id in (t1["id"], t2["id"], t3["id"], t4["id"]):
        assert _delete(client, f"/api/tasks/{task_id}").status_code == 200
    assert _put(client, "/api/settings", {"bt.max_active_downloads": 3}).status_code == 200


def test_download_queue_tighten_limit_and_manual_resume(client: TestClient, engine: FakeTorrentEngine) -> None:
    assert _put(client, "/api/settings", {"bt.max_active_downloads": 3}).status_code == 200
    created = {number: _create(client, number) for number in (1, 2, 3, 4)}
    assert created[4]["state"] == "queued"
    assert created[4]["queue_position"] == 1

    # 调低上限到 1：按加入顺序保留较早的 Q1，较新的 Q2/Q3 进入排队；Q4 仍排队
    assert _put(client, "/api/settings", {"bt.max_active_downloads": 1}).status_code == 200
    items = _items(client)
    assert items[1]["state"] in ("fetching_metadata", "downloading")
    assert items[2]["state"] == "queued" and items[2]["queue_position"] == 1
    assert items[3]["state"] == "queued" and items[3]["queue_position"] == 2
    assert items[4]["state"] == "queued" and items[4]["queue_position"] == 3
    snapshot2 = engine.status(_btih(2))
    assert snapshot2 is not None
    assert snapshot2.state == "paused"
    snapshot3 = engine.status(_btih(3))
    assert snapshot3 is not None
    assert snapshot3.state == "paused"

    # 队列中的任务手工恢复：槽位仍满，不报 409，继续排队
    resume_3 = f"/api/tasks/{created[3]['id']}/resume"
    res = _post(client, resume_3)
    assert res.status_code == 200
    assert res.json()["task"]["state"] == "queued"
    snapshot3 = engine.status(_btih(3))
    assert snapshot3 is not None
    assert snapshot3.state == "paused"

    # 调高上限到 2：队首 Q2 自动恢复，Q3/Q4 依次前移
    assert _put(client, "/api/settings", {"bt.max_active_downloads": 2}).status_code == 200
    items = _items(client)
    assert items[2]["state"] in ("fetching_metadata", "downloading")
    assert items[3]["state"] == "queued" and items[3]["queue_position"] == 1
    assert items[4]["state"] == "queued" and items[4]["queue_position"] == 2

    # 暂停活跃任务 Q1 → 释放槽位，Q3 恢复
    pause_1 = f"/api/tasks/{created[1]['id']}/pause"
    assert _post(client, pause_1).status_code == 200
    items = _items(client)
    assert items[3]["state"] in ("fetching_metadata", "downloading")
    assert items[4]["state"] == "queued" and items[4]["queue_position"] == 1

    # 用户暂停排队中的任务：移出队列且不会被自动恢复
    pause_4 = f"/api/tasks/{created[4]['id']}/pause"
    paused_4 = _post(client, pause_4)
    assert paused_4.status_code == 200
    assert paused_4.json()["task"]["state"] == "paused"
    assert paused_4.json()["task"]["auto_paused"] is False
    assert paused_4.json()["task"]["queue_position"] is None
    items = _items(client)
    assert items[4]["state"] == "paused"
    assert items[4]["auto_paused"] is False

    # 上限调为 1：活跃只剩 Q2/Q3，按加入顺序保留较早的 Q2，Q3 入队排第 1
    assert _put(client, "/api/settings", {"bt.max_active_downloads": 1}).status_code == 200
    items = _items(client)
    assert items[2]["state"] in ("fetching_metadata", "downloading")
    assert items[3]["state"] == "queued" and items[3]["queue_position"] == 1

    # 手工恢复被用户暂停的 Q4：槽位已满 → 进入队列末尾（而非 409）
    resume_4 = f"/api/tasks/{created[4]['id']}/resume"
    resumed_4 = _post(client, resume_4)
    assert resumed_4.status_code == 200
    assert resumed_4.json()["task"]["state"] == "queued"
    assert resumed_4.json()["task"]["queue_position"] == 2
    snapshot4 = engine.status(_btih(4))
    assert snapshot4 is not None
    assert snapshot4.state == "paused"

    # 设为 0 不限：所有排队任务全部恢复，用户暂停的 Q1 保持暂停
    assert _put(client, "/api/settings", {"bt.max_active_downloads": 0}).status_code == 200
    items = _items(client)
    assert items[3]["state"] in ("fetching_metadata", "downloading")
    assert items[4]["state"] in ("fetching_metadata", "downloading")
    assert items[1]["state"] == "paused"
    assert _put(client, "/api/settings", {"bt.max_active_downloads": 3}).status_code == 200


def test_download_queue_persists_and_promotes_after_restart(settings: Settings) -> None:
    engine1 = FakeTorrentEngine(settings)
    with TestClient(create_app(settings, engine=engine1)) as first:
        assert _put(first, "/api/settings", {"bt.max_active_downloads": 1}).status_code == 200
        t1 = _create(first, 1)
        t2 = _create(first, 2)
        assert t2["state"] == "queued"
        ids = (t1["id"], t2["id"])

    engine2 = FakeTorrentEngine(settings)
    with TestClient(create_app(settings, engine=engine2)) as second:
        items = _items(second)
        # 重启后：Q1 继续活跃，Q2 仍为排队状态且引擎处于暂停
        assert items[1]["state"] == "fetching_metadata"
        assert items[2]["state"] == "queued"
        assert items[2]["queue_position"] == 1
        snapshot2 = engine2.status(_btih(2))
        assert snapshot2 is not None
        assert snapshot2.state == "paused"

        # 暂停 Q1 释放槽位 → Q2 重启后同样自动恢复
        pause_1 = f"/api/tasks/{ids[0]}/pause"
        assert _post(second, pause_1).status_code == 200
        items = _items(second)
        assert items[2]["state"] in ("fetching_metadata", "downloading")
        snapshot2 = engine2.status(_btih(2))
        assert snapshot2 is not None
        assert snapshot2.state != "paused"

        for task_id in ids:
            assert _delete(second, f"/api/tasks/{task_id}").status_code == 200
