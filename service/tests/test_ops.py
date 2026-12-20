from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.alerts import AlertService
from app.catalog import parse_catalog_bytes
from app.config import Settings
from app.db import connect, initialize_database, write_settings
from app.engine import FakeTorrentEngine
from app.errors import ApiError
from app.main import create_app
from app.tasks import TaskService
from tests.conftest import sign_headers


def _btih(number: int) -> str:
    return f"{number:040x}"


def _magnet(number: int) -> str:
    return f"magnet:?xt=urn:btih:{_btih(number)}&dn=Game{number}"


def _service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TaskService, FakeTorrentEngine, Settings]:
    settings = Settings(
        data_root=tmp_path / "data",
        gateway_secret="test-gateway-secret-0123456789",
        gateway_max_skew_sec=60,
        public_base_url="https://box.adep.top",
    )
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        # 单测环境根分区可能偏小，默认关闭低空间阈值避免噪声，单独用例再覆盖
        write_settings(conn, {"bt.min_free_space_gb": 0, "bt.seed_ratio_limit": 0.0, "bt.seed_time_limit_hours": 0, "publish.auto_publish": False})
    finally:
        conn.close()
    fake_space = shutil._ntuple_diskusage(total=1024**4, used=0, free=1024**3)
    monkeypatch.setattr("app.tasks.shutil.disk_usage", lambda _path: fake_space)
    engine = FakeTorrentEngine(settings)
    return TaskService(settings, engine), engine, settings


def test_priority_queue_order_and_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tasks, engine, settings = _service(tmp_path, monkeypatch)
    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"bt.max_active_downloads": 1})
    finally:
        conn.close()
    first, _ = tasks.create_task({"magnet": _magnet(1), "title": "first-normal"})
    second, _ = tasks.create_task({"magnet": _magnet(2), "title": "second-high", "priority": "high"})
    third, _ = tasks.create_task({"magnet": _magnet(3), "title": "third-low", "priority": 0})
    assert first["state"] == "fetching_metadata" and first["priority"] == 1
    assert second["state"] == "queued" and second["priority"] == 2
    assert third["state"] == "queued" and third["priority"] == 0
    # 高优先级排在低优先级前面
    assert second["queue_position"] < third["queue_position"]
    # 暂停活跃任务触发仲裁：最高优先级先恢复
    tasks.pause_task(first["id"])
    assert tasks.get_task(second["id"])["state"] in ("fetching_metadata", "downloading")
    assert tasks.get_task(third["id"])["state"] == "queued"
    # 提升 third 为高优先级但晚于 second 加入，仍排在 second 后面；可正常校验与更新
    updated = tasks.update_task(third["id"], {"priority": "high"})
    assert updated["priority"] == 2
    with pytest.raises(ApiError) as exc_info:
        tasks.update_task(third["id"], {"priority": 9})
    assert exc_info.value.status == 400
    with pytest.raises(ApiError):
        tasks.create_task({"magnet": _magnet(4), "priority": True})


def test_low_space_pauses_and_resumes_active_downloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tasks, engine, settings = _service(tmp_path, monkeypatch)
    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"bt.min_free_space_gb": 50})
    finally:
        conn.close()
    monkeypatch.setattr(
        "app.tasks.shutil.disk_usage",
        lambda _path: shutil._ntuple_diskusage(total=1024**4, used=0, free=10 * 1024**3),
    )
    # 预检：剩余空间低于阈值直接 507 且不落库
    with pytest.raises(ApiError) as exc_info:
        tasks.create_task({"magnet": _magnet(10)})
    assert exc_info.value.status == 507
    assert exc_info.value.code == "TSB_LOW_DISK_SPACE"
    assert tasks.list_tasks() == []

    # 空间充足时正常开始下载；随后空间不足由 maintenance 自动暂停并标记 low_space
    monkeypatch.setattr(
        "app.tasks.shutil.disk_usage",
        lambda _path: shutil._ntuple_diskusage(total=1024**4, used=0, free=100 * 1024**3),
    )
    task, _ = tasks.create_task({"magnet": _magnet(11)})
    assert task["state"] == "fetching_metadata"
    monkeypatch.setattr(
        "app.tasks.shutil.disk_usage",
        lambda _path: shutil._ntuple_diskusage(total=1024**4, used=0, free=10 * 1024**3),
    )
    result = tasks.maintenance()
    assert result["downloads"]["low_space_paused"] == 1
    paused = tasks.get_task(task["id"])
    assert paused["state"] == "queued"
    assert paused["auto_paused"] is True
    assert paused["auto_paused_reason"] == "low_space"
    # 低空间期间新任务拒绝
    with pytest.raises(ApiError):
        tasks.create_task({"magnet": _magnet(12)})
    # 空间恢复后自动恢复
    monkeypatch.setattr(
        "app.tasks.shutil.disk_usage",
        lambda _path: shutil._ntuple_diskusage(total=1024**4, used=0, free=100 * 1024**3),
    )
    tasks.maintenance()
    resumed = tasks.get_task(task["id"])
    assert resumed["state"] in ("fetching_metadata", "downloading")
    assert resumed["auto_paused"] is False
    assert resumed["auto_paused_reason"] is None


def test_slow_metadata_downgrade_and_manual_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tasks, engine, settings = _service(tmp_path, monkeypatch)
    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"bt.slow_skip_hours": 6, "bt.max_active_downloads": 1})
    finally:
        conn.close()
    task, _ = tasks.create_task({"magnet": _magnet(20)})
    assert task["state"] == "fetching_metadata"
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET metadata_started_at = ?, total_size = 0 WHERE id = ?",
            (int(time.time()) - 7 * 3600, task["id"]),
        )
    finally:
        conn.close()
    result = tasks.maintenance()
    assert result["downloads"]["slow_skipped"] == 1
    skipped = tasks.get_task(task["id"])
    assert skipped["state"] == "queued"
    assert skipped["auto_paused"] is True
    assert skipped["auto_paused_reason"] == "slow_metadata"
    # 慢任务跳过不会自动重试
    tasks.maintenance()
    assert tasks.get_task(task["id"])["state"] == "queued"
    # 手工恢复后重新开始计时
    resumed = tasks.resume_task(task["id"])
    assert resumed["state"] in ("fetching_metadata", "downloading")
    assert resumed["auto_paused"] is False
    assert resumed["auto_paused_reason"] is None
    # 新任务仍可占用唯一槽位
    other, _ = tasks.create_task({"magnet": _magnet(21)})
    assert other["state"] == "queued"


def test_seed_lifecycle_ratio_and_time_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tasks, engine, settings = _service(tmp_path, monkeypatch)
    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"bt.max_active_seeds": 0, "bt.seed_ratio_limit": 2.0})
    finally:
        conn.close()
    task, _ = tasks.create_task({"magnet": _magnet(30)})
    engine.complete(_btih(30))
    engine.set_snapshot(_btih(30), ratio=1.5)
    tasks.maintenance()
    assert tasks.get_task(task["id"])["state"] == "seeding"
    engine.set_snapshot(_btih(30), ratio=2.5)
    tasks.maintenance()
    timed = tasks.get_task(task["id"])
    assert timed["state"] == "paused"
    assert timed["auto_paused"] is True
    assert timed["auto_paused_reason"] == "seed_lifecycle"
    # 生命周期暂停不会在后续维护里自动恢复
    tasks.maintenance()
    assert tasks.get_task(task["id"])["state"] == "paused"

    # 做种时长限制：构造一个已做种超时但分享率低的条目
    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"bt.seed_ratio_limit": 0.0, "bt.seed_time_limit_hours": 2})
    finally:
        conn.close()
    task2, _ = tasks.create_task({"magnet": _magnet(31)})
    engine.complete(_btih(31))
    tasks.maintenance()  # 进入 seeding 并写 seeding_since
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET seeding_since = ?, ratio = 0.1 WHERE id = ?",
            (int(time.time()) - 3 * 3600, task2["id"]),
        )
    finally:
        conn.close()
    tasks.maintenance()
    expired = tasks.get_task(task2["id"])
    assert expired["state"] == "paused"
    assert expired["auto_paused_reason"] == "seed_lifecycle"


def test_maintenance_reattaches_missing_engine_task_and_keeps_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tasks, engine, settings = _service(tmp_path, monkeypatch)
    task, _ = tasks.create_task({"magnet": _magnet(40)})
    engine._snapshots.pop(_btih(40))  # 模拟引擎重启后丢失句柄
    result = tasks.maintenance()
    assert result["reattached"] == 1
    assert engine.status(_btih(40)) is not None
    assert tasks.get_task(task["id"])["state"] == "fetching_metadata"


def _schema_v2_document() -> dict[str, Any]:
    return {
        "schema_version": 2,
        "console": "psx",
        "sources": {
            "romsets": [
                {"id": "rs1", "topic_id": "9001", "magnet": _magnet(91), "url": "https://example.test/t/9001"}
            ]
        },
        "games": [
            {
                "title": "Metal Gear Solid",
                "alt_titles": "合金装备 | メタルギアソリッド",
                "developer": "Konami",
                "genre": "Action",
                "variants": [
                    {
                        "id": "disc1",
                        "label": "Disc 1",
                        "source_id": "rs1",
                        "file_path": "Metal Gear Solid (USA)/Disc 1.chd",
                    },
                    {
                        "id": "disc2",
                        "label": "Disc 2",
                        "source_id": "rs1",
                        "file_path": "Metal Gear Solid (USA)/Disc 2.chd",
                    },
                ],
            }
        ],
    }


def test_retro_schema_v2_parse_and_variant_task_with_file_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries, bad, duplicate, invalid = parse_catalog_bytes(json.dumps(_schema_v2_document()).encode("utf-8"))
    assert (bad, duplicate, invalid) == (0, 0, 0)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["magnet"] == _magnet(91)
    assert entry["topic_id"] == "9001::Metal Gear Solid (USA)/Disc 1.chd"
    assert entry["selected_file_path"] == "Metal Gear Solid (USA)/Disc 1.chd"
    assert len(entry["variants"]) == 2
    assert "合金装备" in entry["raw"]["titles"]

    tasks, engine, settings = _service(tmp_path, monkeypatch)
    # 把解析结果走一次真实目录导入（简化：直接用 CatalogService 的同步路径）
    from app.catalog import CatalogService

    doc_path = settings.data_root / "local" / "retro.json"
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    doc_path.write_text(json.dumps(_schema_v2_document(), ensure_ascii=False), encoding="utf-8")
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "INSERT INTO catalog_sources (name, type, url, priority, enabled, created_at, updated_at) "
            "VALUES ('Retro', 'local_file', 'local/retro.json', 100, 1, 1, 1)"
        )
        conn.commit()
    finally:
        conn.close()
    CatalogService(settings).sync_due_sources()
    conn = connect(settings.db_path)
    try:
        game = conn.execute("SELECT * FROM games LIMIT 1").fetchone()
    finally:
        conn.close()
    assert game is not None
    # 默认加入任务：带默认 selected_file，且按优先级走
    task, _ = tasks.create_task({"game_id": int(game["id"]), "priority": 2})
    assert task["selected_file"] == "Metal Gear Solid (USA)/Disc 1.chd"
    assert task["priority"] == 2
    assert task["selection_applied"] is False
    # 元数据到达后应用单文件选择
    engine.complete(
        _btih(91),
        files=[
            type("F", (), {"path": "Metal Gear Solid (USA)/Disc 1.chd", "size": 100})(),
            type("F", (), {"path": "Metal Gear Solid (USA)/Disc 2.chd", "size": 200})(),
            type("F", (), {"path": "Other Game/game.chd", "size": 300})(),
        ],
    )
    tasks.maintenance()
    assert engine.selections[_btih(91)] == "Metal Gear Solid (USA)/Disc 1.chd"
    assert tasks.get_task(task["id"])["selection_applied"] is True
    # 选择第二个变体：更新 selected_file，但同一 btih 任务已存在则返回原任务；用新 btih 验证 variant 解析
    conn = connect(settings.db_path)
    try:
        conn.execute("DELETE FROM tasks")
        conn.execute(
            "UPDATE games SET magnet = ? WHERE id = ?", (_magnet(92), int(game["id"]))
        )
        conn.commit()
    finally:
        conn.close()
    task2, _ = tasks.create_task({"game_id": int(game["id"]), "variant_id": "disc2"})
    assert task2["selected_file"] == "Metal Gear Solid (USA)/Disc 2.chd"
    with pytest.raises(ApiError) as exc_info:
        tasks.create_task({"game_id": int(game["id"]), "variant_id": "missing"})
    assert exc_info.value.status == 404


def test_publish_release_versioning_diff_and_rollback(client: TestClient, settings: Settings) -> None:
    def entry(topic_id: str, title: str, number: int) -> dict[str, Any]:
        return {
            "title": title,
            "size": "1.00 GB",
            "magnet": _magnet(number),
            "topic_id": topic_id,
            "url": f"https://example.test/topic/{topic_id}",
            "genre": "Action",
            "developer": "Dev",
        }

    def write_doc(entries: list[dict[str, Any]]) -> None:
        path = settings.data_root / "local" / "main.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")

    write_doc([entry("100", "Game A v1", 1), entry("101", "Game B", 2)])
    post_headers = sign_headers(method="POST", path="/api/catalog/sources")
    created = client.post(
        "/api/catalog/sources",
        json={"name": "Main", "type": "local_file", "url": "local/main.json", "priority": 100},
        headers=post_headers,
    )
    assert created.status_code == 201
    put_headers = sign_headers(method="PUT", path="/api/publish/settings")
    assert client.put("/api/publish/settings", json={"auto_publish": False}, headers=put_headers).status_code == 200
    sync_headers = sign_headers(method="POST", path="/api/catalog/sync")
    assert client.post("/api/catalog/sync", headers=sync_headers).json()["ok"] is True
    rebuild_headers = sign_headers(method="POST", path="/api/publish/rebuild")
    first = client.post("/api/publish/rebuild", headers=rebuild_headers)
    assert first.status_code == 200, first.text
    releases = client.get("/api/publish/releases", headers=sign_headers(path="/api/publish/releases")).json()["items"]
    assert len(releases) == 1 and releases[0]["active"] is True
    assert releases[0]["added_count"] == 2 and releases[0]["item_count"] == 2
    first_id = releases[0]["id"]
    first_sha = releases[0]["sha256"]
    # 内容未变化重复重建不会产生重复版本
    assert client.post("/api/publish/rebuild", headers=rebuild_headers).status_code == 200
    again = client.get("/api/publish/releases", headers=sign_headers(path="/api/publish/releases")).json()["items"]
    assert len(again) == 1

    # 第二轮：A 更新、B 删除、C 新增
    write_doc([entry("100", "Game A v2", 1), entry("102", "Game C", 3)])
    assert client.post("/api/catalog/sync", headers=sync_headers).json()["ok"] is True
    second = client.post("/api/publish/rebuild", headers=rebuild_headers)
    assert second.status_code == 200
    releases = client.get("/api/publish/releases", headers=sign_headers(path="/api/publish/releases")).json()["items"]
    assert len(releases) == 2
    latest = releases[0]
    assert latest["active"] is True and releases[1]["active"] is False
    assert (latest["added_count"], latest["updated_count"], latest["deleted_count"]) == (1, 1, 1)
    public = client.get("/catalog/zh_hans/ZH_Hans_catalog.json")
    assert public.status_code == 200
    assert "Game A v2" in public.text and "Game C" in public.text and "Game B" not in public.text

    rollback_path = f"/api/publish/releases/{first_id}/rollback"
    rollback = client.post(rollback_path, headers=sign_headers(method="POST", path=rollback_path))
    assert rollback.status_code == 200, rollback.text
    assert rollback.json()["publish"]["rolled_back"] is True
    status = client.get("/api/publish", headers=sign_headers(path="/api/publish")).json()
    item = status["items"][0]
    assert item["sha256"] == first_sha and item["item_count"] == 2
    restored = client.get("/catalog/zh_hans/ZH_Hans_catalog.json")
    assert restored.status_code == 200
    assert "Game A v1" in restored.text and "Game B" in restored.text and "Game C" not in restored.text
    releases = client.get("/api/publish/releases", headers=sign_headers(path="/api/publish/releases")).json()["items"]
    assert releases[1]["id"] == first_id and releases[1]["active"] is True


def test_alert_lifecycle_feishu_and_dedupe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tasks, engine, _settings = _service(tmp_path, monkeypatch)
    settings = Settings(
        data_root=tmp_path / "data",
        gateway_secret="test-gateway-secret-0123456789",
        gateway_max_skew_sec=60,
        public_base_url="https://box.adep.top",
        feishu_webhook="https://open.feishu.cn/open-apis/bot/v2/hook/test-token",
    )
    sent: list[tuple[str, dict[str, Any]]] = []
    alerts = AlertService(settings, tasks, engine, sender=lambda url, payload: sent.append((url, dict(payload))))
    task, _ = tasks.create_task({"magnet": _magnet(50)})
    conn = connect(settings.db_path)
    try:
        conn.execute("UPDATE tasks SET state = 'error', error = 'boom' WHERE id = ?", (task["id"],))
    finally:
        conn.close()
    first = alerts.evaluate()
    assert "task_errors" in first["active"]
    assert len(sent) == 1
    assert "TorrentSeedBox" in sent[0][0] + sent[0][1]["content"]["text"]
    assert first["events"][0]["kind"] == "triggered"
    assert first["events"][0]["delivery"] == "sent"
    # 相同告警冷却期内不重复发送/不重复记事件
    second = alerts.evaluate()
    assert second["events"] == []
    assert len(sent) == 1
    # 告警恢复：发送恢复通知并清除活跃告警
    conn = connect(settings.db_path)
    try:
        conn.execute("UPDATE tasks SET state = 'seeding', error = NULL WHERE id = ?", (task["id"],))
    finally:
        conn.close()
    third = alerts.evaluate()
    assert third["active"] == {}
    assert len(sent) == 2
    assert "恢复" in sent[1][1]["content"]["text"]
    assert third["events"][0]["kind"] == "resolved"
    status = alerts.status()
    assert status["webhook_configured"] is True
    assert status["active_count"] == 0
    assert len(status["events"]) == 2

    # 未配置 webhook：只记录一次 unconfigured，不刷屏
    no_hook_settings = Settings(
        data_root=tmp_path / "data",
        gateway_secret="test-gateway-secret-0123456789",
        gateway_max_skew_sec=60,
        public_base_url="https://box.adep.top",
        feishu_webhook=None,
    )
    alerts2 = AlertService(no_hook_settings, tasks, engine)
    conn = connect(settings.db_path)
    try:
        conn.execute("UPDATE tasks SET state = 'error' WHERE id = ?", (task["id"],))
    finally:
        conn.close()
    ev1 = alerts2.evaluate()
    assert ev1["events"][0]["delivery"] == "unconfigured"
    ev2 = alerts2.evaluate()
    assert ev2["events"] == []


class _FakeMediaHealth:
    def __init__(self) -> None:
        self.degraded: list[str] = []
        self.sustained: list[str] = []

    def health(self) -> dict[str, Any]:
        return {
            "degraded_hosts": list(self.degraded),
            "sustained_degraded_hosts": list(self.sustained),
        }


def test_alert_media_host_debounce_and_no_flapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks, engine, _settings = _service(tmp_path, monkeypatch)
    settings = Settings(
        data_root=tmp_path / "data",
        gateway_secret="test-gateway-secret-0123456789",
        gateway_max_skew_sec=60,
        public_base_url="https://box.adep.top",
        feishu_webhook="https://open.feishu.cn/open-apis/bot/v2/hook/test-token",
    )
    media = _FakeMediaHealth()
    sent: list[tuple[str, dict[str, Any]]] = []
    alerts = AlertService(
        settings,
        tasks,
        engine,
        media,
        sender=lambda url, payload: sent.append((url, dict(payload))),
    )
    # 瞬时冷却（未达到持续降级门槛）不告警
    media.degraded = ["fastly.jsdelivr.net"]
    assert alerts.evaluate()["events"] == []
    assert sent == []

    # 持续降级触发一次
    media.sustained = ["fastly.jsdelivr.net"]
    triggered = alerts.evaluate()
    assert [event["kind"] for event in triggered["events"]] == ["triggered"]
    assert "图片镜像冷却中" in sent[0][1]["content"]["text"]
    assert alerts.evaluate()["events"] == []

    # 冷却间隙（degraded 已空但 sustained 仍为真）不误报恢复
    media.degraded = []
    assert alerts.evaluate()["events"] == []

    # 真正恢复后发送一次恢复通知
    media.sustained = []
    resolved = alerts.evaluate()
    assert [event["kind"] for event in resolved["events"]] == ["resolved"]
    assert len(sent) == 2
    assert "恢复" in sent[1][1]["content"]["text"]


def test_healthz_build_info_and_system_endpoints(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TSB_BUILD_REF", "r25")
    monkeypatch.setenv("TSB_BUILD_COMMIT", "abc1234")
    response = client.get("/healthz")
    assert response.json()["build"]["ref"] == "r25"
    assert response.json()["build"]["commit"] == "abc1234"
    alerts = client.get("/api/system/alerts", headers=sign_headers(path="/api/system/alerts"))
    assert alerts.status_code == 200
    assert alerts.json()["webhook_configured"] is False
    media_health = client.get(
        "/api/system/media-health", headers=sign_headers(path="/api/system/media-health")
    )
    assert media_health.status_code == 200
    body = media_health.json()
    assert body["configured"] is True and "stats" in body and "hosts" in body
