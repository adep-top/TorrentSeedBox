"""E2 合集一键安装（base + patch + DLC）单测：计划编排、跳过/冲突、失败隔离、取消、重试、
NSZ 流式兼容与产物清理。全部使用本地夹具 + 假引擎，不操作真实 Switch。
"""

from __future__ import annotations

import struct
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.contentmeta import build_plan, parse_container
from app.db import connect
from app.engine import FakeTorrentEngine
from tests.conftest import sign_headers
from tests.nsz_fixture import write_nsz

BASE_TID = "0100123400000000"
PATCH_TID = "0100123400008000"
DLC1_TID = "0100123400003001"
DLC2_TID = "0100123400003002"


def _signed(method: str, path: str, **extra: str) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers.update(extra)
    return headers


def _write_pfs0(path: Path, entries: dict[str, bytes]) -> None:
    names = list(entries)
    strtab_parts = [name.encode() + b"\x00" for name in names]
    strtab = b"".join(strtab_parts)
    offsets: dict[str, int] = {}
    pos = 0
    for name, part in zip(names, strtab_parts, strict=True):
        offsets[name] = pos
        pos += len(part)
    file_count = len(names)
    entry_table = b""
    data = b""
    for name in names:
        blob = entries[name]
        entry_table += struct.pack("<QQII", len(data), len(blob), offsets[name], 0)
        data += blob
    path.write_bytes(
        b"PFS0" + struct.pack("<III", file_count, len(strtab), 0) + entry_table + strtab + data
    )


def _cnmt_body(title_id: str, version: int, cnmt_type: int, contents: int = 1) -> bytes:
    head = bytearray(0x20)
    head[0:8] = int(title_id, 16).to_bytes(8, "little")
    head[8:12] = struct.pack("<I", version)
    head[12] = cnmt_type
    # contentEntryCount u16 LE @0x10（对齐 nsz 5.0.0 `Fs/Cnmt.py`）。
    head[0x10:0x12] = struct.pack("<H", contents)
    return bytes(head)


# —— 真实 NCA3 头/段表布局夹具（nsz 5.0.0 参考口径；tmp_path 现造，样本不入库） ——


def _inner_pfs0(files: list[tuple[str, bytes]]) -> bytes:
    strtab = b"".join(name.encode("utf-8") + b"\x00" for name, _ in files)
    table = b""
    cursor = 0
    for name, data in files:
        name_off = strtab.find(name.encode("utf-8"))
        table += struct.pack("<QQII", cursor, len(data), name_off, 0)
        cursor += len(data)
    return (
        b"PFS0" + struct.pack("<III", len(files), len(strtab), 0) + table
        + strtab + b"".join(data for _, data in files)
    )


def _build_real_nca_cnmt(
    title_id: str, version: int, cnmt_type: int, contents: int = 1
) -> bytes:
    """构造符合真实 NCA3 头/段表布局的 CNMT NCA 夹具。

    对齐 nsz 5.0.0 `Fs/Nca.py`/`Fs/Pfs0.py`/`Fs/Cnmt.py`：签名1 0x100 + 签名2 0x100，
    magic `NCA3` @0x200；段表 4×0x10 @0x240，`mediaOffset/mediaEndOffset` u32 ×0x200；
    段 0 段文件系统头内 `sectionStart` @0x40，其后为内层 PFS0，内含 `<tid>.cnmt` 记录。
    """
    record = _cnmt_body(title_id, version, cnmt_type, contents)
    inner_pfs0 = _inner_pfs0([(f"{title_id}.cnmt", record)])

    sec_hdr = bytearray(0x200)
    struct.pack_into("<Q", sec_hdr, 0x40, 0x200)
    struct.pack_into("<Q", sec_hdr, 0x48, len(inner_pfs0))

    nca = bytearray(0x280)
    nca[0x200:0x204] = b"NCA3"
    sec_off = ((0x280 + 0x1FF) // 0x200) * 0x200  # 0x400
    nca += bytes(sec_off - len(nca))
    sec_data = bytes(sec_hdr) + inner_pfs0
    sec_end = sec_off + len(sec_data)
    media_end = (sec_end + 0x1FF) // 0x200
    struct.pack_into("<II", nca, 0x240, sec_off // 0x200, media_end)
    nca += sec_data
    nca += bytes(media_end * 0x200 - len(nca))  # NCA 按 0x200 media unit 对齐填充
    return bytes(nca)


def _build_nca3_section(media_off: int, media_end: int, sec_data: bytes) -> bytes:
    """通用 NCA3 头夹具：段 0 表项由调用方给定，用于无效段/越界反例。"""
    nca = bytearray(0x280)
    nca[0x200:0x204] = b"NCA3"
    struct.pack_into("<II", nca, 0x240, media_off, media_end)
    nca += sec_data
    return bytes(nca)


def _build_nca3_inner_pfs0(inner_files: list[tuple[str, bytes]], *, sec_off: int = 0x400) -> bytes:
    """NCA3 + 段 0 内层 PFS0 夹具；`inner_files` 可不含 `.cnmt` 或声明越界尺寸。"""
    inner_pfs0 = _inner_pfs0(inner_files)
    sec_hdr = bytearray(0x200)
    struct.pack_into("<Q", sec_hdr, 0x40, 0x200)
    struct.pack_into("<Q", sec_hdr, 0x48, len(inner_pfs0))
    nca = bytearray(0x280)
    nca[0x200:0x204] = b"NCA3"
    nca += bytes(sec_off - len(nca))
    sec_data = bytes(sec_hdr) + inner_pfs0
    sec_end = sec_off + len(sec_data)
    media_end = (sec_end + 0x1FF) // 0x200
    struct.pack_into("<II", nca, 0x240, sec_off // 0x200, media_end)
    nca += sec_data
    nca += bytes(media_end * 0x200 - len(nca))
    return bytes(nca)


def _legacy_wrong_offset_blob(
    title_id: str, version: int, cnmt_type: int, contents: int = 1
) -> bytes:
    """旧错误偏移口径夹具：magic @0x100、段记录 @0x4000（已被参考实现否定）。"""
    record = _cnmt_body(title_id, version, cnmt_type, contents)
    blob = bytearray(0x4020 + len(record))
    blob[0x100:0x104] = b"NCA3"
    struct.pack_into("<QQ", blob, 0x4000, 0x4020, len(record))
    blob[0x4020:0x4020 + len(record)] = record
    return bytes(blob)


def _write_game_file(
    dir_path: Path,
    file_name: str,
    title_id: str,
    version: int,
    cnmt_type: int,
    *,
    contents: int = 1,
) -> Path:
    entries = {
        f"{title_id}.program.nca": b"PROGRAM-NCA-PAYLOAD",
        f"{title_id}.cnmt.nca": _cnmt_body(title_id, version, cnmt_type, contents),
    }
    path = dir_path / file_name
    _write_pfs0(path, entries)
    return path


def _make_collection(save_dir: Path) -> list[Path]:
    save_dir.mkdir(parents=True, exist_ok=True)
    return [
        _write_game_file(save_dir, f"[{BASE_TID}][v0].nsp", BASE_TID, 0, 0, contents=2),
        _write_game_file(save_dir, f"[{PATCH_TID}][v1507328].nsp", PATCH_TID, 1507328, 1),
        _write_game_file(save_dir, f"[{DLC1_TID}][v0].nsp", DLC1_TID, 0, 2),
        _write_game_file(save_dir, f"[{DLC2_TID}][v0].nsp", DLC2_TID, 0, 2),
    ]


def _register(client: TestClient, device_id: str = "switch-bundle") -> dict[str, Any]:
    resp = client.post(
        "/api/devices/register",
        json={"device_id": device_id, "hostname": "emu-switch", "firmware": "v28"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# —— 计划编排：解析 / 排序 / 跳过 / 冲突 ——


def test_parse_container_reads_cnmt_title_id_version_type(tmp_path: Path) -> None:
    path = _write_game_file(tmp_path, "game.nsp", PATCH_TID, 1507328, 1, contents=3)
    meta = parse_container(path)
    assert meta.title_id == PATCH_TID
    assert meta.version == 1507328
    assert meta.content_type == "patch"
    assert meta.contents == 3
    assert meta.source == "cnmt"


def _write_real_layout_file(
    dir_path: Path,
    file_name: str,
    title_id: str,
    version: int,
    cnmt_type: int,
    *,
    contents: int = 1,
) -> Path:
    entries = {
        f"{title_id}.program.nca": b"PROGRAM-NCA-PAYLOAD",
        f"{title_id}.cnmt.nca": _build_real_nca_cnmt(title_id, version, cnmt_type, contents),
    }
    path = dir_path / file_name
    _write_pfs0(path, entries)
    return path


def test_parse_container_real_layout_nca3_base_direct_read(tmp_path: Path) -> None:
    """真实 NCA3 头/段表布局：本体 base 直读 title_id/version/type/contents。"""
    path = _write_real_layout_file(tmp_path, "base.nsp", BASE_TID, 0, 0, contents=2)
    meta = parse_container(path)
    assert meta.title_id == BASE_TID
    assert meta.version == 0
    assert meta.content_type == "base"
    assert meta.contents == 2
    assert meta.source == "cnmt"
    assert meta.warning == ""


def test_parse_container_real_layout_nca3_patch_direct_read(tmp_path: Path) -> None:
    """真实布局补丁：type=1 → patch，版本/contents 直读。"""
    path = _write_real_layout_file(
        tmp_path, "patch.nsp", PATCH_TID, 1507328, 1, contents=8
    )
    meta = parse_container(path)
    assert meta.title_id == PATCH_TID
    assert meta.version == 1507328
    assert meta.content_type == "patch"
    assert meta.contents == 8
    assert meta.source == "cnmt"


def test_parse_container_real_layout_nca3_dlc_direct_read(tmp_path: Path) -> None:
    """真实布局 DLC：type=2 → dlc。"""
    path = _write_real_layout_file(tmp_path, "dlc.nsp", DLC1_TID, 0, 2, contents=1)
    meta = parse_container(path)
    assert meta.title_id == DLC1_TID
    assert meta.version == 0
    assert meta.content_type == "dlc"
    assert meta.contents == 1
    assert meta.source == "cnmt"


def test_parse_container_real_layout_nca3_in_nsz_direct_read(tmp_path: Path) -> None:
    """外层 NSZ 直通条目内的真实布局 CNMT NCA 同样直读。"""
    entries = {
        f"{PATCH_TID}.cnmt.nca": _build_real_nca_cnmt(PATCH_TID, 1507328, 1, contents=8),
        "demo.tik": b"tik-body",
    }
    path = tmp_path / f"[{PATCH_TID}][v1507328].nsz"
    _write_pfs0(path, entries)
    meta = parse_container(path)
    assert meta.title_id == PATCH_TID
    assert meta.version == 1507328
    assert meta.content_type == "patch"
    assert meta.contents == 8
    assert meta.source == "cnmt"


def test_parse_container_real_layout_invalid_section_falls_back_filename(tmp_path: Path) -> None:
    """段表 mediaEnd ≤ mediaOffset（无效段）：判不可读，回退文件名口径，不伪造元数据。"""
    entries = {
        f"{PATCH_TID}.cnmt.nca": _build_nca3_section(2, 2, b""),
    }
    path = tmp_path / f"[{PATCH_TID}][v1507328].nsp"
    _write_pfs0(path, entries)
    meta = parse_container(path)
    assert meta.title_id == PATCH_TID
    assert meta.version == 1507328
    assert meta.source == "filename"
    assert meta.warning
    assert meta.content_type == "patch"


def test_parse_container_real_layout_section_out_of_bounds_falls_back(tmp_path: Path) -> None:
    """段结束偏移越出条目尺寸：保守回退 filename/guess，不越界读取。"""
    entries = {
        f"{PATCH_TID}.cnmt.nca": _build_nca3_section(2, 0x10000, b""),
    }
    path = tmp_path / f"[{PATCH_TID}][v1507328].nsp"
    _write_pfs0(path, entries)
    meta = parse_container(path)
    assert meta.title_id == PATCH_TID
    assert meta.source == "filename"
    assert meta.warning
    assert meta.content_type == "patch"


def test_parse_container_legacy_wrong_offset_format_falls_back(tmp_path: Path) -> None:
    """旧错误偏移布局（magic@0x100、段记录@0x4000）：新口径不直读，回退文件名/guess。"""
    entries = {
        f"{PATCH_TID}.cnmt.nca": _legacy_wrong_offset_blob(PATCH_TID, 1507328, 1),
    }
    path = tmp_path / f"[{PATCH_TID}][v1507328].nsp"
    _write_pfs0(path, entries)
    meta = parse_container(path)
    assert meta.title_id == PATCH_TID
    assert meta.version == 1507328
    assert meta.source == "filename"
    assert meta.warning
    assert meta.content_type == "patch"


def test_parse_container_inner_pfs0_without_cnmt_falls_back(tmp_path: Path) -> None:
    """内层 PFS0 无 `.cnmt` 条目：判不可读，回退文件名口径。"""
    entries = {
        f"{PATCH_TID}.cnmt.nca": _build_nca3_inner_pfs0([("data.bin", b"hello")]),
    }
    path = tmp_path / f"[{PATCH_TID}][v1507328].nsp"
    _write_pfs0(path, entries)
    meta = parse_container(path)
    assert meta.title_id == PATCH_TID
    assert meta.source == "filename"
    assert meta.warning


def test_parse_container_inner_pfs0_entry_out_of_bounds_falls_back(tmp_path: Path) -> None:
    """内层 PFS0 条目声明尺寸越界：边界校验拦截，回退 guess（文件名无 TitleID）。"""
    strtab = b"data.bin\x00"
    entry_table = struct.pack("<QQII", 0, 0x100000, 0, 0)
    inner_pfs0 = (
        b"PFS0" + struct.pack("<III", 1, len(strtab), 0) + entry_table + strtab + b"hello"
    )
    sec_hdr = bytearray(0x200)
    struct.pack_into("<Q", sec_hdr, 0x40, 0x200)
    struct.pack_into("<Q", sec_hdr, 0x48, len(inner_pfs0))
    nca = bytearray(0x280)
    nca[0x200:0x204] = b"NCA3"
    sec_off = 0x400
    nca += bytes(sec_off - len(nca))
    sec_data = bytes(sec_hdr) + inner_pfs0
    sec_end = sec_off + len(sec_data)
    struct.pack_into(
        "<II", nca, 0x240, sec_off // 0x200, (sec_end + 0x1FF) // 0x200
    )
    nca += sec_data
    entries = {"unknown.cnmt.nca": bytes(nca)}
    path = tmp_path / "mystery.nsp"
    _write_pfs0(path, entries)
    meta = parse_container(path)
    assert meta.title_id == ""
    assert meta.source == "guess"
    assert meta.warning
    assert meta.content_type == "unknown"


def test_plan_orders_base_patch_dlc(tmp_path: Path) -> None:
    files = _make_collection(tmp_path)
    plan = build_plan([parse_container(path) for path in files], installed=None)
    ordered = [(item.content_type, item.title_id) for item in plan.items]
    assert ordered == [
        ("base", BASE_TID),
        ("patch", PATCH_TID),
        ("dlc", DLC1_TID),
        ("dlc", DLC2_TID),
    ]
    assert plan.summary["total"] == 4
    # 无应用列表快照：全部进入 needs_review，不静默跳过。
    assert plan.summary["needs_review"] == 4


def test_plan_patch_highest_version_sorted_first(tmp_path: Path) -> None:
    """同一本体存在多个补丁时，计划按补丁版本降序，最高版本补丁排在最前。"""
    low = _write_game_file(tmp_path, "patch-low.nsp", PATCH_TID, 100, 1)
    high = _write_game_file(tmp_path, "patch-high.nsp", PATCH_TID, 1507328, 1)
    plan = build_plan([parse_container(low), parse_container(high)], installed={})
    patches = [item for item in plan.items if item.content_type == "patch"]
    assert [patch.version for patch in patches] == [1507328, 100]


def test_plan_skips_same_or_newer_installed(tmp_path: Path) -> None:
    files = _make_collection(tmp_path)
    installed = {BASE_TID: [{"version": 0, "type": "0"}]}
    plan = build_plan([parse_container(path) for path in files], installed=installed)
    by_tid = {item.title_id: item for item in plan.items}
    assert by_tid[BASE_TID].status == "skipped"
    assert "同版本/更高版本" in by_tid[BASE_TID].reason
    assert by_tid[PATCH_TID].status == "planned"
    assert by_tid[DLC1_TID].status == "planned"


def test_plan_missing_base_and_duplicate_version_flagged(tmp_path: Path) -> None:
    # 只有 DLC 与补丁、缺本体；补丁同版本出现两次。
    files = [
        _write_game_file(tmp_path, "dlc1.nsp", DLC1_TID, 0, 2),
        _write_game_file(tmp_path, "patch-a.nsp", PATCH_TID, 100, 1),
        _write_game_file(tmp_path, "patch-b.nsp", PATCH_TID, 100, 1),
    ]
    plan = build_plan([parse_container(path) for path in files], installed={})
    reasons = "；".join(plan.issues)
    assert "缺少本体" in reasons
    conflict = [item for item in plan.items if item.status == "conflict"]
    assert len(conflict) == 1
    assert conflict[0].content_type == "patch"


def test_plan_unknown_title_id_needs_review(tmp_path: Path) -> None:
    # 文件名/容器均无 TitleID：不臆造类型，进入 needs_review。
    path = tmp_path / "random.nsp"
    _write_pfs0(path, {"data.nca": b"X"})
    plan = build_plan([parse_container(path)], installed={})
    assert plan.items[0].status == "needs_review"
    assert plan.items[0].content_type == "unknown"


# —— 合集端到端编排（夹具 + 假引擎） ——


def _seed_app_list_snapshot(settings: Any, device_id: str) -> None:
    """写一条空 APP LIST 历史，让合集解析走「已装对比」口径（planned），而非 needs_review。"""
    now = int(time.time())
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "INSERT INTO device_tasks"
            " (device_id, action, title_id, title, nsp_url, state, result_code, result_msg, detail, created_at, updated_at)"
            " VALUES (?, 'app_list', '', 'APP LIST', '', 'done', 0, '', '{}', ?, ?)",
            (device_id, now, now),
        )
        conn.commit()
    finally:
        conn.close()


def _create_bundle(client: TestClient, settings: Any, engine: FakeTorrentEngine, device_id: str) -> dict[str, Any]:
    btih = "c" * 40
    save_dir = settings.data_root / "data" / btih
    _make_collection(save_dir)
    engine.set_snapshot(btih, has_metadata=True, name="Test Bundle")
    engine.complete(btih, files=[])
    _seed_app_list_snapshot(settings, device_id)
    resp = client.post(
        f"/api/devices/{device_id}/bundles",
        json={"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "Test Bundle"},
        headers=_signed("POST", f"/api/devices/{device_id}/bundles"),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["bundle"]


def _report_install_done(client: TestClient, token: str, result_msg: str = "PUSH dl=1200 1200 install rc=0 ok") -> None:
    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    install = next(item for item in pending if item["action"] == "install")
    rep = client.post(
        f"/api/devices/me/tasks/{install['id']}/report",
        json={"state": "done", "result_code": 0, "result_msg": result_msg},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200, rep.text


def test_bundle_create_sync_complete_installs_in_order(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    reg = _register(client, "switch-bundle-ok")
    token = reg["token"]
    bundle = _create_bundle(client, settings, engine, "switch-bundle-ok")
    assert bundle["state"] == "queued"
    items = bundle["items"]
    assert [item["content_type"] for item in items] == ["base", "patch", "dlc", "dlc"]

    # 逐项推进：合集编排创建首项 job，设备链路派发票据；回写完成后再进入下一项。
    for expected in ("base", "patch", "dlc", "dlc"):
        client.app.state.bundles.sync_bundles()
        client.app.state.devices.sync_download_jobs()
        fresh = client.app.state.bundles.get_bundle(bundle["id"])
        active = [item for item in fresh["items"] if item["state"] in ("planned", "installing")]
        assert active, "合集应始终存在未完成项"
        assert active[0]["content_type"] == expected
        _report_install_done(client, token)
        client.app.state.devices.sync_download_jobs()
        client.app.state.bundles.sync_bundles()

    final = client.app.state.bundles.get_bundle(bundle["id"])
    assert final["state"] == "done"
    assert all(item["state"] == "done" for item in final["items"])
    for item in final["items"]:
        assert item["result_code"] == 0
        assert item["product_sha256"]
        assert item["device_task_id"]


def test_bundle_item_nsz_converts_through_existing_pipeline(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    """合集内 NSZ 条目复用既有阶段 A/B 转换链路，转换产物签票据并安装。"""
    reg = _register(client, "switch-bundle-nsz")
    token = reg["token"]
    btih = "e" * 40
    save_dir = settings.data_root / "data" / btih
    save_dir.mkdir(parents=True, exist_ok=True)
    _write_game_file(save_dir, f"[{BASE_TID}][v0].nsp", BASE_TID, 0, 0)
    plaintext = b"NSZ-PIPELINE-" * 200
    write_nsz(save_dir / f"[{PATCH_TID}][v1507328].nsz", plaintext)
    engine.set_snapshot(btih, has_metadata=True, name="NSZ Bundle")
    engine.complete(btih, files=[])
    _seed_app_list_snapshot(settings, reg["device_id"])

    bundle = client.app.state.bundles.create_bundle(
        reg["device_id"], {"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "NSZ Bundle"}
    )
    assert [item["content_type"] for item in bundle["items"]] == ["base", "patch"]

    # 本体直通安装完成。
    client.app.state.bundles.sync_bundles()
    client.app.state.devices.sync_download_jobs()
    _report_install_done(client, token)
    client.app.state.devices.sync_download_jobs()
    client.app.state.bundles.sync_bundles()

    # 补丁 NSZ：进入转换子状态，下一轮转换完成后派发票据。
    client.app.state.bundles.sync_bundles()
    client.app.state.devices.sync_download_jobs()
    jobs = client.app.state.devices.list_download_jobs(reg["device_id"])
    nsz_job = next(job for job in jobs if job["source_file_rel"].endswith(".nsz"))
    assert nsz_job["source_format"] == "nsz"
    client.app.state.devices.sync_download_jobs()
    _report_install_done(client, token)
    client.app.state.devices.sync_download_jobs()
    client.app.state.bundles.sync_bundles()

    final = client.app.state.bundles.get_bundle(bundle["id"])
    assert final["state"] == "done"
    patch_item = next(item for item in final["items"] if item["content_type"] == "patch")
    assert patch_item["state"] == "done"
    assert patch_item["product_sha256"]
    assert patch_item["device_task_id"]
    # NSZ 补丁安装完成后，其 job 唯一临时推送文件同样由自动清理 fs_delete 下发。
    all_tasks = client.app.state.devices.device_tasks(reg["device_id"])
    nsz_cleanups = [t for t in all_tasks if t["action"] == "fs_delete"]
    assert len(nsz_cleanups) == 2  # 本体 + NSZ 补丁各一条


def _pending(client: TestClient, token: str) -> list[dict[str, Any]]:
    return client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]


def test_bundle_install_per_item_cleanup_and_no_shutdown(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    """D33 收口：合集逐项安装闭环——

    - 每项安装完成后，对应 job 的 `tsb_push_job_<id>.nsp` 临时推送文件由自动清理
      `fs_delete` 下发（路径与 job 一一对应）；
    - 全链路不下发 `reboot`/`shutdown`（`on_install_done_action=none` 保持）；
    - 逐项终态 `done`、`result_code=0`、源/产物哈希与设备任务 ID 落库。
    """
    reg = _register(client, "switch-bundle-cleanup")
    token = reg["token"]
    bundle = _create_bundle(client, settings, engine, "switch-bundle-cleanup")
    assert [item["content_type"] for item in bundle["items"]] == ["base", "patch", "dlc", "dlc"]

    cleaned_paths: list[str] = []
    for expected in ("base", "patch", "dlc", "dlc"):
        client.app.state.bundles.sync_bundles()
        client.app.state.devices.sync_download_jobs()
        fresh = client.app.state.bundles.get_bundle(bundle["id"])
        active = [item for item in fresh["items"] if item["state"] in ("planned", "installing")]
        assert active, "合集应始终存在未完成项"
        assert active[0]["content_type"] == expected
        active_item = active[0]

        pending = _pending(client, token)
        install = next(item for item in pending if item["action"] == "install")
        push_path = str(install["params"]["path"])
        assert push_path.startswith("/switch/agent/tsb_push_job_")
        assert push_path.endswith(".nsp")
        # 推送路径与该合集项绑定的下载 job 一一对应。
        assert f"tsb_push_job_{active_item['device_download_job_id']}.nsp" in push_path
        cleaned_paths.append(push_path)

        # 回写安装完成；自动清理在终态收口时同步下发。
        rep = client.post(
            f"/api/devices/me/tasks/{install['id']}/report",
            json={"state": "done", "result_code": 0, "result_msg": "PUSH dl=1200 1200 install rc=0 ok"},
            headers={"X-Device-Token": token},
        )
        assert rep.status_code == 200, rep.text
        client.app.state.devices.sync_download_jobs()
        client.app.state.bundles.sync_bundles()

        pending = _pending(client, token)
        fs_items = [item for item in pending if item["action"] == "fs_delete"]
        assert any(str(item["params"]["path"]) == push_path for item in fs_items), pending

    final = client.app.state.bundles.get_bundle(bundle["id"])
    assert final["state"] == "done"
    assert all(item["state"] == "done" for item in final["items"])
    for item in final["items"]:
        assert item["result_code"] == 0
        assert item["source_sha256"]
        assert item["product_sha256"]
        assert item["device_task_id"]

    # 每条临时推送路径唯一，清理任务与各 job 一一对应。
    assert len(set(cleaned_paths)) == 4
    all_tasks = client.app.state.devices.device_tasks(reg["device_id"])
    cleanups = [t for t in all_tasks if t["action"] == "fs_delete"]
    assert len(cleanups) == 4
    assert sorted(str(t["params"]["path"]) for t in cleanups) == sorted(cleaned_paths)
    # 全链路未下发任何 reboot/shutdown 任务（不自动关机/重启）。
    assert not any(t["action"] in ("reboot", "shutdown") for t in all_tasks)


def test_bundle_failure_isolated_and_retryable(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    reg = _register(client, "switch-bundle-fail")
    token = reg["token"]
    bundle = _create_bundle(client, settings, engine, "switch-bundle-fail")

    # 首项安装成功。
    client.app.state.bundles.sync_bundles()
    client.app.state.devices.sync_download_jobs()
    _report_install_done(client, token)
    client.app.state.devices.sync_download_jobs()
    client.app.state.bundles.sync_bundles()

    # 第二项安装失败：其余项不被污染，合集聚合为 failed。
    client.app.state.bundles.sync_bundles()
    client.app.state.devices.sync_download_jobs()
    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    install = next(item for item in pending if item["action"] == "install")
    rep = client.post(
        f"/api/devices/me/tasks/{install['id']}/report",
        json={"state": "failed", "result_code": 1, "result_msg": "install rc=71 nomem"},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200
    client.app.state.devices.sync_download_jobs()
    client.app.state.bundles.sync_bundles()

    failed = client.app.state.bundles.get_bundle(bundle["id"])
    assert failed["state"] == "failed"
    item_states = [item["state"] for item in failed["items"]]
    assert item_states[0] == "done"
    assert item_states[1] == "failed"
    assert "nomem" in failed["items"][1]["result_msg"]
    # 失败项之后的 DLC 尚未启动，未被污染。
    assert item_states[2] == "planned"
    assert item_states[3] == "planned"

    # 整体重试：仅失败项回到 planned，已完成项保持 done。
    retry = client.post(
        f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/retry",
        json={"confirmed": True},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/retry"),
    )
    assert retry.status_code == 200, retry.text
    retried = retry.json()["bundle"]
    assert [item["state"] for item in retried["items"]] == ["done", "planned", "planned", "planned"]

    # 重试后逐项推进直到合集闭环（剩余补丁 + 两个 DLC）。
    for _ in range(3):
        client.app.state.bundles.sync_bundles()
        client.app.state.devices.sync_download_jobs()
        _report_install_done(client, token)
        client.app.state.devices.sync_download_jobs()
        client.app.state.bundles.sync_bundles()
    final = client.app.state.bundles.get_bundle(bundle["id"])
    assert final["state"] == "done"
    assert all(item["state"] == "done" for item in final["items"])


def test_bundle_item_retry_targets_single_item(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    reg = _register(client, "switch-bundle-retry")
    token = reg["token"]
    bundle = _create_bundle(client, settings, engine, "switch-bundle-retry")

    # 跑通首项；第二项失败。
    client.app.state.bundles.sync_bundles()
    client.app.state.devices.sync_download_jobs()
    _report_install_done(client, token)
    client.app.state.devices.sync_download_jobs()
    client.app.state.bundles.sync_bundles()
    client.app.state.bundles.sync_bundles()
    client.app.state.devices.sync_download_jobs()
    pending = client.get("/api/devices/me/tasks", headers={"X-Device-Token": token}).json()["items"]
    install = next(item for item in pending if item["action"] == "install")
    rep = client.post(
        f"/api/devices/me/tasks/{install['id']}/report",
        json={"state": "failed", "result_code": 1, "result_msg": "install rc=48"},
        headers={"X-Device-Token": token},
    )
    assert rep.status_code == 200
    client.app.state.devices.sync_download_jobs()
    client.app.state.bundles.sync_bundles()

    failed_bundle = client.app.state.bundles.get_bundle(bundle["id"])
    failed_item = next(item for item in failed_bundle["items"] if item["state"] == "failed")

    item_retry = client.post(
        f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/items/{failed_item['id']}/retry",
        json={"confirmed": True},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/items/{failed_item['id']}/retry"),
    )
    assert item_retry.status_code == 200, item_retry.text
    retried_item = next(item for item in item_retry.json()["bundle"]["items"] if item["id"] == failed_item["id"])
    assert retried_item["state"] == "planned"
    assert retried_item["result_msg"] == ""


def test_bundle_cancel_marks_pending_items(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    reg = _register(client, "switch-bundle-cancel")
    bundle = _create_bundle(client, settings, engine, "switch-bundle-cancel")

    # 未确认取消被拒。
    denied = client.post(
        f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/cancel",
        json={"confirmed": False},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/cancel"),
    )
    assert denied.status_code == 400
    assert denied.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"

    confirmed = client.post(
        f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/cancel",
        json={"confirmed": True},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/cancel"),
    )
    assert confirmed.status_code == 200
    canceled = confirmed.json()["bundle"]
    assert canceled["state"] == "canceled"
    assert all(item["state"] == "canceled" for item in canceled["items"])

    # 已取消合集不可重试。
    retry = client.post(
        f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/retry",
        json={"confirmed": True},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/retry"),
    )
    assert retry.status_code == 409


def test_bundle_retry_requires_confirmed(client: TestClient, settings: Any, engine: FakeTorrentEngine) -> None:
    reg = _register(client, "switch-bundle-noconfirm")
    bundle = _create_bundle(client, settings, engine, "switch-bundle-noconfirm")
    resp = client.post(
        f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/retry",
        json={"confirmed": False},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/retry"),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"


def test_bundle_preview_returns_plan_without_persisting(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    reg = _register(client, "switch-bundle-preview")
    btih = "d" * 40
    save_dir = settings.data_root / "data" / btih
    _make_collection(save_dir)
    engine.set_snapshot(btih, has_metadata=True, name="Preview Bundle")
    engine.complete(btih, files=[])

    # 先建立既有下载任务（模拟此前已下载）；preview 必须复用该任务，不新建任何 DB 行。
    existing, _duplicate = client.app.state.tasks.create_task(
        {"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "Preview Bundle"}
    )
    conn = connect(settings.db_path)
    try:
        task_count_before = conn.execute("SELECT COUNT(*) AS c FROM tasks").fetchone()["c"]
    finally:
        conn.close()

    preview = client.post(
        f"/api/devices/{reg['device_id']}/bundles/preview",
        json={"magnet": f"magnet:?xt=urn:btih:{btih}"},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/preview"),
    )
    assert preview.status_code == 200, preview.text
    plan = preview.json()["plan"]
    assert [item["content_type"] for item in plan["items"]] == ["base", "patch", "dlc", "dlc"]
    assert preview.json()["source_file_count"] == 4

    conn = connect(settings.db_path)
    try:
        task_count_after = conn.execute("SELECT COUNT(*) AS c FROM tasks").fetchone()["c"]
        bundle_count = conn.execute("SELECT COUNT(*) AS c FROM device_install_bundles").fetchone()["c"]
        item_count = conn.execute("SELECT COUNT(*) AS c FROM device_bundle_items").fetchone()["c"]
    finally:
        conn.close()
    assert task_count_after == task_count_before, "preview 不得创建下载任务"
    assert bundle_count == 0 and item_count == 0, "preview 不得落库合集/计划项"

    listed = client.get(
        f"/api/devices/{reg['device_id']}/bundles",
        headers=_signed("GET", f"/api/devices/{reg['device_id']}/bundles"),
    ).json()["items"]
    assert listed == []


def test_bundle_preview_without_existing_task_returns_empty_plan(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    """无既有任务时 preview 返回空计划 + 明确 issue，不创建任务、不报错。"""
    reg = _register(client, "switch-bundle-preview-empty")
    btih = "e" * 40
    conn = connect(settings.db_path)
    try:
        before = conn.execute("SELECT COUNT(*) AS c FROM tasks").fetchone()["c"]
    finally:
        conn.close()

    preview = client.post(
        f"/api/devices/{reg['device_id']}/bundles/preview",
        json={"magnet": f"magnet:?xt=urn:btih:{btih}"},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/preview"),
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["source_file_count"] == 0
    assert body["plan"]["items"] == []
    assert any("尚未下载" in issue for issue in body["plan"]["issues"])

    conn = connect(settings.db_path)
    try:
        after = conn.execute("SELECT COUNT(*) AS c FROM tasks").fetchone()["c"]
    finally:
        conn.close()
    assert after == before


def test_bundle_rejects_bad_payload(client: TestClient, settings: Any, engine: FakeTorrentEngine) -> None:
    reg = _register(client, "switch-bundle-bad")
    resp = client.post(
        f"/api/devices/{reg['device_id']}/bundles",
        json={"magnet": "not-a-magnet"},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles"),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "TSB_INVALID_REQUEST"


# —— 异步计划落库 / 待复核拦截 / 跨设备 IDOR / 元数据解析 ——


def test_bundle_creates_plan_after_download_completes(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    """创建时源文件未落盘：合集先 queued，下载完成后后台解析计划并逐项安装，不误标 done。"""
    reg = _register(client, "switch-bundle-async")
    token = reg["token"]
    btih = "f" * 40
    save_dir = settings.data_root / "data" / btih
    engine.set_snapshot(btih, has_metadata=True, name="Async Bundle")
    engine.complete(btih, files=[])
    _seed_app_list_snapshot(settings, reg["device_id"])

    resp = client.post(
        f"/api/devices/{reg['device_id']}/bundles",
        json={"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "Async Bundle"},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles"),
    )
    assert resp.status_code == 201, resp.text
    bundle = resp.json()["bundle"]
    assert bundle["state"] == "queued"
    assert bundle["items"] == []

    # 下载尚未落盘：同步一轮仍无计划项，不提前建 item、不误标 done。
    client.app.state.bundles.sync_bundles()
    fresh = client.app.state.bundles.get_bundle(bundle["id"])
    assert fresh["state"] == "queued"
    assert fresh["items"] == []

    # 下载完成、源文件出现：后台解析计划并落库计划项。
    _make_collection(save_dir)
    engine.complete(btih, files=[])
    client.app.state.bundles.sync_bundles()
    fresh = client.app.state.bundles.get_bundle(bundle["id"])
    assert [item["content_type"] for item in fresh["items"]] == ["base", "patch", "dlc", "dlc"]

    # 逐项安装闭环（同既有端到端用例）。
    for expected in ("base", "patch", "dlc", "dlc"):
        client.app.state.bundles.sync_bundles()
        client.app.state.devices.sync_download_jobs()
        fresh = client.app.state.bundles.get_bundle(bundle["id"])
        active = [item for item in fresh["items"] if item["state"] in ("planned", "installing")]
        assert active, "合集应始终存在未完成项"
        assert active[0]["content_type"] == expected
        _report_install_done(client, token)
        client.app.state.devices.sync_download_jobs()
        client.app.state.bundles.sync_bundles()

    final = client.app.state.bundles.get_bundle(bundle["id"])
    assert final["state"] == "done"
    assert all(item["state"] == "done" for item in final["items"])


def test_bundle_failed_task_marks_bundle_failed(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    """下载任务失败且无文件：合集明确 failed，原因落到 bundle.error。"""
    reg = _register(client, "switch-bundle-download-fail")
    btih = "9" * 40
    engine.set_snapshot(btih, has_metadata=True, name="Fail Bundle")
    engine.complete(btih, files=[])

    resp = client.post(
        f"/api/devices/{reg['device_id']}/bundles",
        json={"magnet": f"magnet:?xt=urn:btih:{btih}"},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles"),
    )
    assert resp.status_code == 201, resp.text
    bundle = resp.json()["bundle"]

    # 将底层任务置为 error 并写入失败原因，模拟下载失败。
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET state = 'error', error = 'tracker 不可达，下载中断' WHERE btih = ?",
            (btih,),
        )
        conn.commit()
    finally:
        conn.close()

    client.app.state.bundles.sync_bundles()
    fresh = client.app.state.bundles.get_bundle(bundle["id"])
    assert fresh["state"] == "failed"
    assert "tracker 不可达" in fresh["error"]


def test_bundle_needs_review_blocks_auto_install(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    """设备应用列表未同步：全部 needs_review，不自动建 job 安装，合集 failed 并写明复核数量。"""
    reg = _register(client, "switch-bundle-review")
    btih = "a" * 40
    save_dir = settings.data_root / "data" / btih
    _make_collection(save_dir)
    engine.set_snapshot(btih, has_metadata=True, name="Review Bundle")
    engine.complete(btih, files=[])
    # 故意不写 app_list 历史 → 全部 needs_review。

    resp = client.post(
        f"/api/devices/{reg['device_id']}/bundles",
        json={"magnet": f"magnet:?xt=urn:btih:{btih}"},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles"),
    )
    assert resp.status_code == 201, resp.text
    bundle = resp.json()["bundle"]
    assert all(item["state"] == "needs_review" for item in bundle["items"])

    client.app.state.bundles.sync_bundles()
    fresh = client.app.state.bundles.get_bundle(bundle["id"])
    assert fresh["state"] == "failed"
    assert "待人工复核" in fresh["error"]
    assert all(item["device_download_job_id"] is None for item in fresh["items"])


def test_bundle_idor_across_devices_returns_404(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    """路径 device_id 与合集归属不一致时 404，防跨设备访问。"""
    reg_a = _register(client, "switch-bundle-a")
    reg_b = _register(client, "switch-bundle-b")
    btih = "b" * 40
    save_dir = settings.data_root / "data" / btih
    _make_collection(save_dir)
    engine.set_snapshot(btih, has_metadata=True, name="IDOR Bundle")
    engine.complete(btih, files=[])
    _seed_app_list_snapshot(settings, reg_a["device_id"])

    resp = client.post(
        f"/api/devices/{reg_a['device_id']}/bundles",
        json={"magnet": f"magnet:?xt=urn:btih:{btih}"},
        headers=_signed("POST", f"/api/devices/{reg_a['device_id']}/bundles"),
    )
    assert resp.status_code == 201, resp.text
    bundle = resp.json()["bundle"]

    cases = [
        ("GET", f"/api/devices/{reg_b['device_id']}/bundles/{bundle['id']}"),
        ("POST", f"/api/devices/{reg_b['device_id']}/bundles/{bundle['id']}/cancel"),
        ("POST", f"/api/devices/{reg_b['device_id']}/bundles/{bundle['id']}/retry"),
    ]
    for method, path in cases:
        if method == "GET":
            r = client.get(path, headers=_signed("GET", path))
        else:
            r = client.post(path, json={"confirmed": True}, headers=_signed("POST", path))
        assert r.status_code == 404, (method, path, r.text)
        assert r.json()["error"]["code"] == "TSB_BUNDLE_NOT_FOUND"


def test_parse_container_reads_plaintext_cnmt_xml(tmp_path: Path) -> None:
    """明文 `*.cnmt.xml` 口径对齐设备端 cnmt_xml.cpp（Application/Patch/AddOnContent）。"""
    xml_body = (
        b"<ContentMeta>"
        b"<Type>Application</Type>"
        b"<Id>0x0100123400000000</Id>"
        b"<Version>16777216</Version>"
        b"</ContentMeta>"
    )
    entries = {
        "0100123400000000.program.nca": b"PROGRAM-NCA-PAYLOAD",
        "0100123400000000.cnmt.xml": xml_body,
    }
    path = tmp_path / "game.nsp"
    _write_pfs0(path, entries)
    meta = parse_container(path)
    assert meta.title_id == "0100123400000000"
    assert meta.version == 16777216
    assert meta.content_type == "base"
    assert meta.source == "cnmt"


def _encrypted_cnmt_blob() -> bytes:
    """构造段加密/不可读的 CNMT NCA 夹具：旧错误偏移布局 + 密文体（0xAA 填充）。

    新口径在 0x200 看不到 NCA3 魔数、正文首字节不符合程序 TitleID，判定不可读；
    段加密/损坏场景的保守回退路径仍由本夹具覆盖。
    """
    blob = bytearray(0x4020 + 0x1A)
    blob[0x100:0x104] = b"NCA3"
    struct.pack_into("<QQ", blob, 0x4000, 0x4020, 0x1A)
    blob[0x4020:0x4020 + 0x1A] = b"\xaa" * 0x1A
    return bytes(blob)


def _unreadable_cnmt_ncz() -> bytes:
    """构造不可读的 CNMT NCZ 条目：0x4000 保留头 + NCZSECTN 占位，正文为 0xAA 密文填充。

    合集解析路径不做 NCZ 解压/解密，条目落到不可读分支后回退文件名口径。
    """
    ncz = bytearray(0x4020 + 0x1A)
    ncz[0x4000:0x4008] = b"NCZSECTN"
    ncz[0x4020:0x4020 + 0x1A] = b"\xaa" * 0x1A
    return bytes(ncz)


def test_parse_container_encrypted_cnmt_falls_back_to_filename(tmp_path: Path) -> None:
    """D35：加密/不可读 NCA 段解析失败时回退文件名口径，不伪造 CNMT 元数据。"""
    tid = PATCH_TID
    entries = {
        f"{tid}.program.nca": b"PROGRAM-PAYLOAD",
        f"{tid}.cnmt.nca": _encrypted_cnmt_blob(),
    }
    path = tmp_path / f"[{tid}][v1507328].nsp"
    _write_pfs0(path, entries)
    meta = parse_container(path)
    assert meta.title_id == tid
    assert meta.version == 1507328
    assert meta.source == "filename"
    assert meta.warning, "加密段回退应给出 warning"
    assert meta.content_type == "patch"  # 后缀 8000 推断


def test_parse_container_encrypted_unknown_title_id_goes_review(tmp_path: Path) -> None:
    """D35：容器加密且文件名无 TitleID → 无法识别，计划项进 needs_review，不静默跳过。"""
    entries = {
        "unknown.program.nca": b"PROGRAM-PAYLOAD",
        "unknown.cnmt.nca": _encrypted_cnmt_blob(),
    }
    path = tmp_path / "random.nsp"
    _write_pfs0(path, entries)
    meta = parse_container(path)
    assert meta.title_id == ""
    assert meta.source == "guess"
    assert meta.warning
    plan = build_plan([meta], installed=None)
    assert plan.items[0].status == "needs_review"
    assert plan.items[0].content_type == "unknown"


def test_parse_container_garbage_falls_back_to_guess(tmp_path: Path) -> None:
    """D35：容器损坏/非 PFS0 时异常被隔离，不臆造元数据，计划项进 needs_review。"""
    path = tmp_path / "random.nsp"
    path.write_bytes(bytes(range(256)))
    meta = parse_container(path)
    assert meta.title_id == ""
    assert meta.source == "guess"
    assert meta.warning
    assert meta.content_type == "unknown"
    plan = build_plan([meta], installed={})
    assert plan.items[0].status == "needs_review"
    assert plan.items[0].content_type == "unknown"


def test_parse_container_nsz_encrypted_cnmt_falls_back_to_filename(tmp_path: Path) -> None:
    """D35：NSZ 内 CNMT 段不可读（NCZ 密文），回退文件名口径并带低置信度 warning。"""
    tid = PATCH_TID
    entries = {
        f"{tid}.cnmt.ncz": _unreadable_cnmt_ncz(),
        "demo.tik": b"tik-body",
    }
    path = tmp_path / f"[{tid}][v1507328].nsz"
    _write_pfs0(path, entries)
    meta = parse_container(path)
    assert meta.title_id == tid
    assert meta.version == 1507328
    assert meta.source == "filename"
    assert meta.warning, "不可读 CNMT 回退应给出 warning"
    assert meta.content_type == "patch"  # 后缀 8000 推断


def test_parse_container_nsz_unknown_title_id_goes_review(tmp_path: Path) -> None:
    """D35：NSZ 容器不可读且文件名无 TitleID → source=guess，计划项进 needs_review，不静默跳过。"""
    entries = {"unknown.cnmt.ncz": _unreadable_cnmt_ncz()}
    path = tmp_path / "mystery.nsz"
    _write_pfs0(path, entries)
    meta = parse_container(path)
    assert meta.title_id == ""
    assert meta.source == "guess"
    assert meta.warning
    plan = build_plan([meta], installed=None)
    assert plan.items[0].status == "needs_review"
    assert plan.items[0].content_type == "unknown"


# —— D37：待复核项人工放行 / 标记已装 / 快照自动解除 ——


def _create_review_bundle(client: TestClient, settings: Any, engine: FakeTorrentEngine, device_id: str) -> dict[str, Any]:
    """不写 APP LIST 快照：全部条目进入 needs_review。"""
    btih = "a" * 40
    save_dir = settings.data_root / "data" / btih
    _make_collection(save_dir)
    engine.set_snapshot(btih, has_metadata=True, name="Review Bundle")
    engine.complete(btih, files=[])
    resp = client.post(
        f"/api/devices/{device_id}/bundles",
        json={"magnet": f"magnet:?xt=urn:btih:{btih}", "title": "Review Bundle"},
        headers=_signed("POST", f"/api/devices/{device_id}/bundles"),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["bundle"]


def test_bundle_review_approve_moves_item_to_planned(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    reg = _register(client, "switch-bundle-review-approve")
    bundle = _create_review_bundle(client, settings, engine, reg["device_id"])
    item = next(i for i in bundle["items"] if i["content_type"] == "base")
    assert item["state"] == "needs_review"

    resp = client.post(
        f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/items/{item['id']}/review",
        json={"decision": "approve", "confirmed": True},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/items/{item['id']}/review"),
    )
    assert resp.status_code == 200, resp.text
    fresh = next(i for i in resp.json()["bundle"]["items"] if i["id"] == item["id"])
    assert fresh["state"] == "planned"
    assert fresh["skip_reason"] == ""


def test_bundle_review_mark_installed_skips_item(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    reg = _register(client, "switch-bundle-review-mark")
    bundle = _create_review_bundle(client, settings, engine, reg["device_id"])
    item = next(i for i in bundle["items"] if i["content_type"] == "dlc")

    resp = client.post(
        f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/items/{item['id']}/review",
        json={"decision": "mark_installed", "confirmed": True},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/items/{item['id']}/review"),
    )
    assert resp.status_code == 200, resp.text
    fresh = next(i for i in resp.json()["bundle"]["items"] if i["id"] == item["id"])
    assert fresh["state"] == "skipped"
    assert "已装" in fresh["skip_reason"]


def test_bundle_review_requires_confirmed_and_rejects_wrong_state(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    reg = _register(client, "switch-bundle-review-guard")
    bundle = _create_review_bundle(client, settings, engine, reg["device_id"])
    item = bundle["items"][0]

    denied = client.post(
        f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/items/{item['id']}/review",
        json={"decision": "approve", "confirmed": False},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/items/{item['id']}/review"),
    )
    assert denied.status_code == 400
    assert denied.json()["error"]["code"] == "TSB_CONFIRM_REQUIRED"

    bad_decision = client.post(
        f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/items/{item['id']}/review",
        json={"decision": "explode", "confirmed": True},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles/{bundle['id']}/items/{item['id']}/review"),
    )
    assert bad_decision.status_code == 400
    assert bad_decision.json()["error"]["code"] == "TSB_INVALID_REQUEST"


def test_bundle_review_idor_across_devices_404(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    reg_a = _register(client, "switch-bundle-review-a")
    reg_b = _register(client, "switch-bundle-review-b")
    bundle = _create_review_bundle(client, settings, engine, reg_a["device_id"])
    item = bundle["items"][0]
    resp = client.post(
        f"/api/devices/{reg_b['device_id']}/bundles/{bundle['id']}/items/{item['id']}/review",
        json={"decision": "approve", "confirmed": True},
        headers=_signed("POST", f"/api/devices/{reg_b['device_id']}/bundles/{bundle['id']}/items/{item['id']}/review"),
    )
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "TSB_BUNDLE_NOT_FOUND"


def test_app_list_snapshot_auto_releases_review_items(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    """D37：APP LIST 快照回传后，可判定的待复核项自动解除（已装跳过 / 否则进入计划），无需人工放行。"""
    reg = _register(client, "switch-bundle-review-auto")
    bundle = _create_review_bundle(client, settings, engine, reg["device_id"])
    # 无快照：合集聚合为 failed，写明复核数量。
    client.app.state.bundles.sync_bundles()
    blocked = client.app.state.bundles.get_bundle(bundle["id"])
    assert blocked["state"] == "failed"
    assert "待人工复核" in blocked["error"]

    # 回传一份空 APP LIST 快照：所有条目无已装记录 → 自动回到 planned。
    _seed_app_list_snapshot(settings, reg["device_id"])
    client.app.state.bundles.sync_bundles()
    fresh = client.app.state.bundles.get_bundle(bundle["id"])
    assert all(i["state"] != "needs_review" for i in fresh["items"])
    assert any(i["state"] == "planned" for i in fresh["items"])


# —— D34：源任务下载超时回收 ——


def test_bundle_stalled_source_task_times_out(
    client: TestClient, settings: Any, engine: FakeTorrentEngine
) -> None:
    """源任务卡在下载类状态超过 timeout_cleanup_sec 仍无文件：合集 failed 并写明超时原因。"""
    reg = _register(client, "switch-bundle-timeout")
    btih = "c" * 40
    engine.set_snapshot(btih, has_metadata=True, name="Timeout Bundle")
    engine.complete(btih, files=[])
    resp = client.post(
        f"/api/devices/{reg['device_id']}/bundles",
        json={"magnet": f"magnet:?xt=urn:btih:{btih}"},
        headers=_signed("POST", f"/api/devices/{reg['device_id']}/bundles"),
    )
    assert resp.status_code == 201, resp.text
    bundle = resp.json()["bundle"]

    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE tasks SET state = 'downloading', updated_at = ? WHERE btih = ?",
            (int(time.time()) - 100, btih),
        )
        conn.commit()
    finally:
        conn.close()

    class _FakeCfg:
        def config(self) -> dict[str, Any]:
            return {"timeout_cleanup_sec": 1}

    client.app.state.bundles.notifier = _FakeCfg()
    client.app.state.bundles.sync_bundles()
    fresh = client.app.state.bundles.get_bundle(bundle["id"])
    assert fresh["state"] == "failed"
    assert "下载超时" in fresh["error"]


def test_parse_container_does_not_read_whole_large_file(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """大条目只按 offset/size 局部 seek 读取；断言读取总量受限于头部上限，不整文件入内存。"""
    read_bytes = 0
    original_open = Path.open

    def counting_open(self: Path, mode: str = "rb", *args: Any, **kwargs: Any) -> Any:
        handle = original_open(self, mode, *args, **kwargs)
        original_read = handle.read

        def counted_read(size: int = -1) -> bytes:
            nonlocal read_bytes
            chunk = original_read(size)
            read_bytes += len(chunk)
            return chunk

        handle.read = counted_read  # type: ignore[method-assign]
        return handle

    monkeypatch.setattr(Path, "open", counting_open)

    # 条目声明 2 GiB，但实际不写数据（落在文件洞）；解析不得读满声明大小。
    names = ["big.program.nca"]
    strtab = b"big.program.nca\x00"
    entry_table = struct.pack("<QQII", 0, 2 * 1024**3, 0, 0)
    path = tmp_path / "big.nsp"
    path.write_bytes(
        b"PFS0" + struct.pack("<III", len(names), len(strtab), 0) + entry_table + strtab
    )
    parse_container(path)
    assert read_bytes <= 0x4020 + 128
