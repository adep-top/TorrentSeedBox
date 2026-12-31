"""F2 已安装应用库增强（docs/17 §F F2）单测。

覆盖：空快照、698 规模夹具、2048 未匹配、目录名称/封面匹配、类型筛选 / 搜索 / 排序、
来源与版本推断、JSON+CSV 导出、缺版本字段提示不造假、权限 / 只读 / 导出安全与边界。
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.engine import FakeTorrentEngine
from app.main import create_app
from tests.conftest import sign_headers


def _headers(method: str, target: str, email: str = "adep@foxmail.com") -> dict[str, str]:
    # 网关签名基串为 path + query（origin_form_target），带查询时必须整体签名。
    return sign_headers(method=method, path=target, email=email)


def _get(client: TestClient, target: str, email: str = "adep@foxmail.com"):
    return client.get(target, headers=_headers("GET", target, email))


def _register(client: TestClient, device_id: str = "switch-apps") -> dict[str, Any]:
    resp = client.post("/api/devices/register", json={"device_id": device_id, "firmware": "v47"})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _seed_catalog(
    settings: Settings,
    *,
    title_id: str,
    title: str,
    cover: str = "",
    size_bytes: int | None = None,
    raw_version: str = "",
) -> None:
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "INSERT INTO catalog_sources (name, type, url, created_at, updated_at)"
            " VALUES ('seed', 'json_url', 'https://box.adep.top/s/seed', 1, 1)"
        )
        conn.execute(
            "INSERT INTO games (topic_id, exported_topic_id, source_id, title, title_clean,"
            " size_bytes, cover, magnet, title_id, raw_json, first_seen_at, updated_at)"
            " VALUES (?, ?, 1, ?, ?, ?, ?, '', ?, ?, 1, 1)",
            (
                f"t-{title_id[:8]}",
                f"e-{title_id[:8]}",
                title,
                title,
                size_bytes,
                cover,
                title_id,
                json.dumps({"version": raw_version}, ensure_ascii=False) if raw_version else "{}",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _report_app_list(client: TestClient, token: str, lines: list[str]) -> None:
    dispatch_path = "/api/devices/switch-apps/dispatch"
    dispatched = client.post(
        dispatch_path,
        json={"action": "app_list"},
        headers=_headers("POST", dispatch_path),
    )
    assert dispatched.status_code == 201, dispatched.text
    task_id = dispatched.json()["task"]["id"]
    msg = "\n".join(lines) + "\nEND\n"
    rep = client.post(
        f"/api/devices/me/tasks/{task_id}/report",
        json={"state": "done", "result_code": 0, "result_msg": msg},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text


def _seed_install_task(settings: Settings, *, title_id: str, title: str, state: str = "done") -> None:
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "INSERT INTO device_tasks (device_id, action, title_id, title, nsp_url, state,"
            " result_code, result_msg, detail, created_at, updated_at, reported_at)"
            " VALUES ('switch-apps', 'install', ?, ?, '', ?, 0, '', '{}', 1, 1, 1)",
            (title_id, title, state),
        )
        conn.commit()
    finally:
        conn.close()


def _seed_bundle_item(settings: Settings, *, title_id: str, item_id: int, state: str = "done") -> None:
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "INSERT INTO device_install_bundles (id, device_id, name, torrent_task_id, source_payload,"
            " state, summary, error, created_at, updated_at, finished_at)"
            " VALUES (1, 'switch-apps', '测试合集', 1, '{}', 'done', '{}', '', 1, 1, 1)"
        )
        conn.execute(
            "INSERT INTO device_bundle_items (id, bundle_id, position, title_id, file_name,"
            " content_type, version, state, skip_reason, result_code, result_msg,"
            " source_sha256, product_sha256, device_task_id, created_at, updated_at)"
            " VALUES (?, 1, 1, ?, 'game.nsp', 'base', 0, ?, '', 0, '', '', '', '', 1, 1)",
            (item_id, title_id, state),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def client(settings: Settings, engine: FakeTorrentEngine) -> Iterator[TestClient]:
    with TestClient(create_app(settings, engine=engine)) as test_client:
        yield test_client


def test_empty_snapshot_library_and_export(client: TestClient, settings: Settings) -> None:
    _register(client)
    lib = "/api/devices/switch-apps/apps/library"
    resp = _get(client, lib)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["total"] == 0
    assert data["items"] == []
    assert data["summary"] == {"total": 0, "matched": 0, "unmatched": 0, "by_type": {}, "by_source": {}}
    assert data["data_limits"]  # 限制提示始终存在

    csv_target = "/api/devices/switch-apps/apps/export?format=csv"
    csv_resp = client.get(csv_target, headers=_headers("GET", csv_target))
    assert csv_resp.status_code == 200
    raw = csv_resp.content
    assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM
    text = raw.decode("utf-8-sig")
    assert "TitleID" in text
    assert len(text.strip().splitlines()) == 1  # 仅表头

    json_target = "/api/devices/switch-apps/apps/export?format=json"
    json_resp = client.get(json_target, headers=_headers("GET", json_target))
    assert json_resp.status_code == 200
    payload = json.loads(json_resp.content)
    assert payload["items"] == []
    assert payload["summary"]["total"] == 0


def test_library_matches_catalog_and_marks_unmatched(
    client: TestClient, settings: Settings
) -> None:
    reg = _register(client)
    _seed_catalog(
        settings,
        title_id="01004ea00df70000",
        title="PICO PARK",
        cover="covers/pico.jpg",
        size_bytes=2_400_000,
        raw_version="1.0.0",
    )
    _report_app_list(
        client,
        reg["token"],
        [
            "A 01004EA00DF70000 v=65536 st=sd type=80",
            "A 01179E9B38A60000 v=0 st=nand type=80",  # 2048 nx.js，未收录
        ],
    )

    resp = _get(client, "/api/devices/switch-apps/apps/library")
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    by_tid = {item["title_id"]: item for item in items}

    matched = by_tid["01004ea00df70000"]
    assert matched["matched"] is True
    assert matched["name"] == "PICO PARK"
    assert matched["cover"] == "covers/pico.jpg"
    assert matched["size_bytes"] == 2_400_000
    assert matched["catalog_version"] == "1.0.0"
    assert matched["patch_status"] == "missing_patch"  # 配对补丁未在快照

    unmatched = by_tid["01179e9b38a60000"]
    assert unmatched["matched"] is False
    assert unmatched["name"] == ""
    assert unmatched["cover"] == ""
    assert unmatched["size_bytes"] is None
    assert unmatched["catalog_version"] == ""
    assert unmatched["update_status"] == "unknown"
    assert "未收录" in unmatched["update_reason"]


def test_patch_paired_when_present_in_snapshot(client: TestClient, settings: Settings) -> None:
    reg = _register(client)
    _report_app_list(
        client,
        reg["token"],
        [
            "A 01004EA00DF70000 v=65536 st=sd type=80",
            "A 01004EA00DF70800 v=1507328 st=sd type=81",
        ],
    )
    resp = _get(client, "/api/devices/switch-apps/apps/library")
    assert resp.status_code == 200, resp.text
    base = next(i for i in resp.json()["items"] if i["title_id"] == "01004ea00df70000")
    patch = next(i for i in resp.json()["items"] if i["title_id"] == "01004ea00df70800")
    assert base["patch_status"] == "has_patch"
    assert patch["patch_status"] == "not_base"


def test_source_inference_task_bundle_unknown(client: TestClient, settings: Settings) -> None:
    reg = _register(client)
    _seed_install_task(settings, title_id="01004ea00df70000", title="PICO PARK", state="done")
    _seed_bundle_item(settings, title_id="01179e9b38a60000", item_id=1)
    _report_app_list(
        client,
        reg["token"],
        [
            "A 01004EA00DF70000 v=65536 st=sd type=80",
            "A 01179E9B38A60000 v=0 st=nand type=80",
            "A 0100000000000099 v=0 st=sd type=99",
        ],
    )
    resp = _get(client, "/api/devices/switch-apps/apps/library")
    items = resp.json()["items"]
    by_tid = {i["title_id"]: i for i in items}

    task_item = by_tid["01004ea00df70000"]
    assert task_item["source"] == "task"
    assert task_item["source_label"] == "平台任务"
    assert "任务 #" in task_item["source_basis"]

    bundle_item = by_tid["01179e9b38a60000"]
    assert bundle_item["source"] == "bundle"
    assert bundle_item["source_label"] == "合集安装"
    assert "合集项 #" in bundle_item["source_basis"]

    unknown_item = by_tid["0100000000000099"]
    assert unknown_item["source"] == "unknown"
    assert unknown_item["source_label"] == "未知来源"
    assert "无安装任务" in unknown_item["source_basis"]


def test_type_filter_search_and_sort(client: TestClient, settings: Settings) -> None:
    reg = _register(client)
    _report_app_list(
        client,
        reg["token"],
        [
            "A 0100AAAA00000001 v=1 st=sd type=80",
            "A 0100AAAA00000002 v=2 st=sd type=81",
            "A 0100AAAA00000003 v=3 st=nand type=82",
            "A 0100AAAA00000004 v=4 st=sd type=99",
        ],
    )
    base_path = "/api/devices/switch-apps/apps/library"

    dlc = _get(client, f"{base_path}?type=dlc").json()
    assert [i["title_id"] for i in dlc["items"]] == ["0100aaaa00000003"]

    unknown = _get(client, f"{base_path}?type=unknown").json()
    assert [i["title_id"] for i in unknown["items"]] == ["0100aaaa00000004"]

    patch = _get(client, f"{base_path}?type=patch").json()
    assert [i["title_id"] for i in patch["items"]] == ["0100aaaa00000002"]

    search = _get(client, f"{base_path}?q=0100AAAA00000003").json()
    assert search["total"] == 1
    assert search["items"][0]["title_id"] == "0100aaaa00000003"

    by_version = _get(client, f"{base_path}?sort=version&order=desc").json()
    assert [i["version"] for i in by_version["items"]] == [4, 3, 2, 1]

    paged = _get(client, f"{base_path}?page=2&page_size=2").json()
    assert paged["total"] == 4
    assert len(paged["items"]) == 2
    assert paged["page"] == 2
    assert paged["page_size"] == 2


def test_missing_catalog_version_hint_does_not_fabricate(client: TestClient, settings: Settings) -> None:
    _seed_catalog(settings, title_id="01004ea00df70000", title="PICO PARK", cover="", raw_version="")
    reg = _register(client)
    _report_app_list(
        client,
        reg["token"],
        ["A 01004EA00DF70000 v=65536 st=sd type=80"],
    )
    resp = _get(client, "/api/devices/switch-apps/apps/library")
    item = resp.json()["items"][0]
    assert item["matched"] is True
    assert item["catalog_version"] == ""  # 目录缺版本字段，留空不造假
    assert item["update_status"] == "unknown"
    assert "缺少版本信息" in item["update_reason"]


def test_csv_export_escapes_and_matches_filter(client: TestClient, settings: Settings) -> None:
    _seed_catalog(
        settings,
        title_id="0100aaaa00000001",
        title='PICO, "The" Game',
        cover="",
        raw_version="",
    )
    reg = _register(client)
    _report_app_list(
        client,
        reg["token"],
        [
            "A 0100AAAA00000001 v=1 st=sd type=80",
            "A 0100AAAA00000002 v=2 st=sd type=81",
        ],
    )
    target = "/api/devices/switch-apps/apps/export?format=csv&type=base"
    resp = client.get(target, headers=_headers("GET", target))
    assert resp.status_code == 200
    raw = resp.content
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0][0] == "TitleID"
    assert len(rows) == 2  # 表头 + 1 条本体
    assert rows[1][0] == "0100aaaa00000001"
    assert rows[1][1] == 'PICO, "The" Game'  # 逗号 / 引号被 csv 转义后可正确还原


def test_json_export_full_payload(client: TestClient, settings: Settings) -> None:
    reg = _register(client)
    _report_app_list(
        client,
        reg["token"],
        ["A 0100AAAA00000001 v=1 st=sd type=80"],
    )
    target = "/api/devices/switch-apps/apps/export?format=json"
    resp = client.get(target, headers=_headers("GET", target))
    assert resp.status_code == 200
    payload = json.loads(resp.content)
    assert payload["summary"]["total"] == 1
    assert payload["items"][0]["title_id"] == "0100aaaa00000001"
    assert payload["data_limits"]


def test_readonly_can_view_and_export(client: TestClient) -> None:
    reg = _register(client)
    _report_app_list(
        client,
        reg["token"],
        ["A 01179E9B38A60000 v=0 st=nand type=80"],
    )
    view = _get(client, "/api/devices/switch-apps/apps/library", email="guest@example.com")
    assert view.status_code == 200
    assert view.json()["total"] == 1

    export_target = "/api/devices/switch-apps/apps/export?format=json"
    export = client.get(export_target, headers=_headers("GET", export_target, email="guest@example.com"))
    assert export.status_code == 200


def test_unknown_device_404_and_invalid_params(client: TestClient) -> None:
    resp = _get(client, "/api/devices/nobody/apps/library")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "TSB_DEVICE_NOT_FOUND"

    _register(client)
    bad_target = "/api/devices/switch-apps/apps/export?format=xml"
    bad_format = client.get(bad_target, headers=_headers("GET", bad_target))
    assert bad_format.status_code == 400
    assert bad_format.json()["error"]["code"] == "TSB_INVALID_REQUEST"

    bad_page_target = "/api/devices/switch-apps/apps/library?page=abc"
    bad_page = client.get(bad_page_target, headers=_headers("GET", bad_page_target))
    assert bad_page.status_code == 400


def test_698_scale_fixture_pagination_and_export_cap(client: TestClient, settings: Settings) -> None:
    """真实 698 条规模夹具：混合本体/补丁/DLC/未知；分页全量、导出条目不超上限。"""
    reg = _register(client)
    lines: list[str] = []
    for idx in range(698):
        kind = idx % 4
        ttype = {0: "80", 1: "81", 2: "82", 3: "99"}[kind]
        storage = "sd" if idx % 2 == 0 else "nand"
        tid = f"0100{idx:012x}"
        lines.append(f"A {tid.upper()} v={idx} st={storage} type={ttype}")
    _report_app_list(client, reg["token"], lines)

    base = "/api/devices/switch-apps/apps/library"
    first = _get(client, f"{base}?page=1&page_size=200").json()
    assert first["total"] == 698
    assert len(first["items"]) == 200
    last = _get(client, f"{base}?page=4&page_size=200").json()
    assert len(last["items"]) == 98

    export_target = "/api/devices/switch-apps/apps/export?format=json"
    export = client.get(export_target, headers=_headers("GET", export_target))
    assert export.status_code == 200
    payload = json.loads(export.content)
    assert len(payload["items"]) == 698
    assert payload["summary"]["unmatched"] == 698  # 未种目录，全部未收录
