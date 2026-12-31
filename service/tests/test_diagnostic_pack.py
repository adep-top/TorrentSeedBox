"""F1 设备一键诊断包单测（docs/17 §F F1）。

覆盖：接口权限（管理员/写权限 / 只读 403 / 404）、ZIP 结构与分区、脱敏
（token / URL 查询串 / 票据 / 密码 / Bearer）、分区读取失败降级 warning、
平台侧既有日志尾部读取与缺失/失败降级、大小/条数上限、敏感列不泄露。
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.acl import INSTALL, VIEW
from app.diagnostic_pack import LIMITS, LogReadError, redact_str, redact_value
from tests.conftest import app_for, sign_headers

_ADMIN = "adep@foxmail.com"
_GUEST = "guest@example.test"


def _headers(method: str, path: str, email: str) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers["X-Adep-Email"] = email
    return headers


def _seed_device(client: TestClient, name: str = "诊断设备") -> tuple[str, str]:
    created = client.post(
        "/api/devices",
        json={"name": name},
        headers=sign_headers(method="POST", path="/api/devices"),
    ).json()
    device_id = created["device"]["device_id"]
    token = created["token"]
    client.post(
        "/api/devices/me/heartbeat",
        json={
            "machine_state": "idle",
            "firmware": "v47",
            "capabilities": ["install"],
            "battery": 80,
            "charging": True,
            "storage_free": 123_456_789,
            "uptime_s": 60,
            "sd": 1,
            "sd_free": 35_000_000_000,
            "sd_total": 99_000_000_000,
        },
        headers={"X-Device-Token": token},
    )
    return device_id, token


def _pack_json(
    client: TestClient, device_id: str, email: str = _ADMIN, await_log: bool = False
) -> dict[str, Any]:
    query = "format=json" + ("&await_log=true" if await_log else "")
    path = f"/api/devices/{device_id}/diagnostic-pack?{query}"
    resp = client.get(path, headers=_headers("GET", path, email))
    assert resp.status_code == 200, resp.text
    return resp.json()


# —— 脱敏纯函数 ——


def test_redact_token() -> None:
    assert redact_str("tsbd_abcDEF1234567890") == "tsbd_<redacted>"
    assert "zzzz" not in redact_str("prefix tsbd_zzzz suffix")


def test_redact_url_secret_query() -> None:
    url = "https://box.adep.top/path?token=secret123&key=xyz&ticket=tt1&name=keep"
    out = redact_str(url)
    assert "secret123" not in out
    assert "xyz" not in out
    assert "tt1" not in out
    assert "name=keep" in out
    assert "token=<redacted>" in out


def test_redact_download_ticket_url() -> None:
    url = "/api/device-downloads/secret-ticket-abc?x=1"
    out = redact_str(url)
    assert "secret-ticket-abc" not in out
    assert "/api/device-downloads/<redacted>" in out


def test_redact_password_and_bearer() -> None:
    assert redact_str("password=hunter2") == "password=<redacted>"
    assert redact_str("api_key=abcd-1234") == "api_key=<redacted>"
    assert redact_str("Authorization: Bearer abc.def_123") == "Authorization: Bearer <redacted>"


def test_redact_value_masks_secret_keys() -> None:
    payload = {"token": "tsbd_abc", "nsp_url": "https://h/x", "note": "ok", "items": [{"ticket": "t1"}]}
    out = redact_value(payload)
    assert out["token"] == "<redacted>"
    assert out["items"][0]["ticket"] == "<redacted>"
    assert out["note"] == "ok"


# —— 接口与 ZIP 结构 ——


def test_pack_admin_returns_zip_with_all_sections(client: TestClient) -> None:
    device_id, _ = _seed_device(client)
    resp = client.get(
        f"/api/devices/{device_id}/diagnostic-pack",
        headers=_headers("GET", f"/api/devices/{device_id}/diagnostic-pack", _ADMIN),
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "application/zip"
    archive = zipfile.ZipFile(io.BytesIO(resp.content))
    names = set(archive.namelist())
    assert names == {
        "manifest.json",
        "device.json",
        "apps_list.json",
        "tasks.json",
        "events.json",
        "alerts.json",
        "audit.json",
        "sys25_log.json",
    }
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["schema_version"] == 1
    assert manifest["device_id"] == device_id
    assert set(manifest["sections"]) == {n[:-5] for n in names if n != "manifest.json"}
    device = json.loads(archive.read("device.json"))
    assert device["device_id"] == device_id
    assert device["firmware"] == "v47"
    assert device["capabilities"] == ["install"]
    # 敏感列不得进入诊断包
    serialized = resp.content.decode("utf-8", errors="replace")
    for forbidden in ("token_enc", "token_hash", "prev_token_enc", "prev_token_hash"):
        assert forbidden not in serialized


def test_pack_json_format(client: TestClient) -> None:
    device_id, _ = _seed_device(client)
    pack = _pack_json(client, device_id)
    assert set(pack["sections"]) == {
        "device",
        "apps_list",
        "tasks",
        "events",
        "alerts",
        "audit",
        "sys25_log",
    }
    assert pack["manifest"]["device_id"] == device_id


def test_pack_unknown_device_404(client: TestClient) -> None:
    resp = client.get(
        "/api/devices/sw-nonexistent/diagnostic-pack?format=json",
        headers=_headers("GET", "/api/devices/sw-nonexistent/diagnostic-pack?format=json", _ADMIN),
    )
    assert resp.status_code == 404


def test_readonly_guest_forbidden(client: TestClient) -> None:
    device_id, _ = _seed_device(client)
    resp = client.get(
        f"/api/devices/{device_id}/diagnostic-pack?format=json",
        headers=_headers("GET", f"/api/devices/{device_id}/diagnostic-pack?format=json", _GUEST),
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"


def test_acl_view_only_forbidden_write_perm_granted_ok(client: TestClient) -> None:
    device_id, _ = _seed_device(client)
    grant_path = f"/api/devices/{device_id}/acl"
    # 仅 view：无写权限 → 403 TSB_FORBIDDEN_DEVICE（已配置 ACL 口径）
    client.put(
        grant_path,
        json={"actor_kind": "email", "actor_key": _GUEST, "permissions": [VIEW]},
        headers=_headers("PUT", grant_path, _ADMIN),
    )
    denied = client.get(
        f"/api/devices/{device_id}/diagnostic-pack?format=json",
        headers=_headers("GET", f"/api/devices/{device_id}/diagnostic-pack?format=json", _GUEST),
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "TSB_FORBIDDEN_DEVICE"

    # 授 install（写权限）→ 200
    client.put(
        grant_path,
        json={"actor_kind": "email", "actor_key": _GUEST, "permissions": [VIEW, INSTALL]},
        headers=_headers("PUT", grant_path, _ADMIN),
    )
    ok = client.get(
        f"/api/devices/{device_id}/diagnostic-pack?format=json",
        headers=_headers("GET", f"/api/devices/{device_id}/diagnostic-pack?format=json", _GUEST),
    )
    assert ok.status_code == 200, ok.text


# —— 分区降级与日志尾部 ——


def test_section_failure_degrades_to_warning(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    device_id, _ = _seed_device(client)
    app = app_for(client)
    svc = app.state.devices

    def _boom(_device_id: str) -> dict[str, Any]:
        raise RuntimeError("apps snapshot boom")

    monkeypatch.setattr(svc, "device_apps", _boom)
    pack = _pack_json(client, device_id)
    assert any("apps_list" in warning for warning in pack["manifest"]["warnings"])
    assert pack["sections"]["apps_list"]["available"] is False
    # 其它分区仍在
    assert pack["sections"]["device"]["device_id"] == device_id


def test_syslog_missing_file_degrades_to_warning(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    device_id, _ = _seed_device(client)
    app = app_for(client)
    svc = app.state.devices
    monkeypatch.setattr(
        svc,
        "read_device_log_tail",
        lambda _device_id, **kwargs: {
            "available": False,
            "reason": "offline",
            "message": "设备离线（心跳超时），未发起读取。",
        },
    )
    path = f"/api/devices/{device_id}/diagnostic-pack?format=json&await_log=true"
    pack = client.get(path, headers=_headers("GET", path, _ADMIN)).json()
    syslog = pack["sections"]["sys25_log"]
    assert syslog["available"] is False
    assert syslog["reason"] == "offline"
    assert any("sys25_log" in warning for warning in pack["manifest"]["warnings"])


def test_syslog_tail_read_existing_file(client: TestClient, settings: Any) -> None:
    device_id, _ = _seed_device(client)
    log_dir = settings.data_root / "diagnostic-logs" / device_id
    log_dir.mkdir(parents=True, exist_ok=True)
    line_count = LIMITS["log_tail_lines"] + 50
    (log_dir / "sys25.log").write_text(
        "\n".join(f"line {i} " + "x" * 70 for i in range(line_count)) + "\n", encoding="utf-8"
    )
    pack = _pack_json(client, device_id)
    syslog = pack["sections"]["sys25_log"]
    assert syslog["available"] is True
    assert syslog["truncated"] is True
    assert len(syslog["tail_lines"]) == LIMITS["log_tail_lines"]
    assert syslog["tail_lines"][-1] == f"line {line_count - 1} " + "x" * 70


def test_syslog_read_error_maps_to_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import diagnostic_pack

    def _raise(_path: Path) -> int:
        raise OSError("disk on fire")

    monkeypatch.setattr(diagnostic_pack.Path, "stat", _raise)
    with pytest.raises(LogReadError):
        diagnostic_pack._read_log_tail(Path("/tmp/does-not-exist-sys25.log"), 16_384, 200)


# —— 上限 ——


def test_section_oversize_is_truncated_and_still_parseable() -> None:
    from app.diagnostic_pack import _serialize_section

    big_items = [
        {"title_id": f"{i:016x}", "version": 1, "detail": "x" * 300} for i in range(5_000)
    ]
    payload = {"device_id": "sw-x", "items": big_items, "truncated": False}
    out = _serialize_section(payload, "apps_list")
    assert json.loads(out)["truncated"] is True
    assert len(out) <= LIMITS["max_section_bytes"]


def test_build_pack_contains_audit_record_for_export_action(client: TestClient) -> None:
    device_id, _ = _seed_device(client)
    pack = _pack_json(client, device_id)
    actions = [item.get("action") for item in pack["sections"]["audit"]["items"]]
    assert "device.diagnostic_pack" in actions


# —— G1：实时抓取接入诊断包 ——


def _patch_fetcher(client: TestClient, monkeypatch: pytest.MonkeyPatch, result: dict[str, Any] | Exception) -> None:
    app = app_for(client)
    svc = app.state.devices

    def _fetcher(_device_id: str, **kwargs: Any) -> dict[str, Any]:
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(svc, "read_device_log_tail", _fetcher)


def test_real_time_tail_included_in_pack(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    device_id, _ = _seed_device(client)
    _patch_fetcher(
        client,
        monkeypatch,
        {
            "available": True,
            "source": "device_real_time",
            "file_bytes": 765_852,
            "truncated": True,
            "tail_lines": ["boot line 1", "boot line 2"],
            "tail_bytes": 30,
            "elapsed_ms": 420,
        },
    )
    pack = _pack_json(client, device_id, await_log=True)
    syslog = pack["sections"]["sys25_log"]
    assert syslog["available"] is True
    assert syslog["source"] == "device_real_time"
    assert syslog["tail_lines"] == ["boot line 1", "boot line 2"]
    assert syslog["file_bytes"] == 765_852
    assert syslog["elapsed_ms"] == 420


@pytest.mark.parametrize(
    "reason",
    ["offline", "timeout", "file_not_found", "device_error"],
)
def test_real_time_fetch_degrades_without_blocking(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    device_id, _ = _seed_device(client)
    _patch_fetcher(
        client,
        monkeypatch,
        {"available": False, "reason": reason, "message": f"降级：{reason}"},
    )
    pack = _pack_json(client, device_id, await_log=True)
    syslog = pack["sections"]["sys25_log"]
    assert syslog["available"] is False
    assert syslog["reason"] == reason
    assert any("sys25_log" in warning for warning in pack["manifest"]["warnings"])
    # 其它分区仍在
    assert pack["sections"]["device"]["device_id"] == device_id
    assert "tasks" in pack["sections"]


def test_real_time_fetch_exception_degrades_to_warning(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    device_id, _ = _seed_device(client)
    _patch_fetcher(client, monkeypatch, RuntimeError("boom"))
    pack = _pack_json(client, device_id, await_log=True)
    syslog = pack["sections"]["sys25_log"]
    assert syslog["available"] is False
    assert syslog["reason"] == "fetch_error"


def test_pack_redacts_fetched_log_secret(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    device_id, _ = _seed_device(client)
    secret_lines = [
        "Authorization: Bearer tsbd_secretABC1234567890",
        "download https://box.adep.top/s/path?token=secret789&name=keep",
        "password=hunter2password",
        "normal boot line",
    ]
    _patch_fetcher(
        client,
        monkeypatch,
        {"available": True, "source": "device_real_time", "file_bytes": 900, "truncated": False,
         "tail_lines": secret_lines, "tail_bytes": 180, "elapsed_ms": 300},
    )
    secrets = ["secretABC1234567890", "secret789", "hunter2password"]

    pack = _pack_json(client, device_id, await_log=True)
    json_text = json.dumps(pack["sections"]["sys25_log"], ensure_ascii=False)
    for secret in secrets:
        assert secret not in json_text

    zip_path = f"/api/devices/{device_id}/diagnostic-pack?await_log=true"
    resp = client.get(
        zip_path,
        headers=_headers("GET", zip_path, _ADMIN),
    )
    assert resp.status_code == 200, resp.text
    archive = zipfile.ZipFile(io.BytesIO(resp.content))
    blob = "\n".join(archive.read(name).decode("utf-8", errors="replace") for name in archive.namelist())
    for secret in secrets:
        assert secret not in blob


def test_fs_read_action_rejected_at_public_dispatch(client: TestClient) -> None:
    path = "/api/devices/switch-01/dispatch"
    resp = client.post(
        path,
        json={"action": "fs_read"},
        headers=sign_headers(method="POST", path=path),
    )
    assert resp.status_code == 400

